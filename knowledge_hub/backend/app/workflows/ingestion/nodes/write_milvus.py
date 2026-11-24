"""将完成向量化的文档切片写入 Milvus。"""

from threading import Lock
from typing import Any

from app.config import Settings, get_settings
from app.errors import ValidationBusinessError
from app.integrations.milvus import MilvusStorage
from app.workflows.ingestion.base import NodeBase
from app.workflows.ingestion.state import IngestionState


_collection_init_lock = Lock()


class WriteMilvus(NodeBase):
    """初始化切片 Collection，并按 source_id 幂等写入全部切片。"""

    name = "write_milvus"

    def __init__(self, settings: Settings | None = None) -> None:
        """受控导入可指定配置副本；原导入 Graph 的默认目标保持不变。"""
        super().__init__()
        self.settings = settings

    def process(self, state: IngestionState) -> dict[str, Any]:
        """将完成向量化的文档切片幂等写入 Milvus。"""

        chunks = state.get("chunks")
        if not chunks:
            raise ValidationBusinessError("chunks不能为空")

        source_id = state.get("source_id")
        if not source_id:
            raise ValidationBusinessError("source_id不能为空")

        dense_vector = chunks[0].get("dense_vector")
        if not dense_vector:
            raise ValidationBusinessError("Dense 向量不能为空")

        # 根据真实向量计算维度，避免把 BGE-M3 的向量维度写死。
        dense_dimension = len(dense_vector)

        settings = self.settings or get_settings()
        collection_name = settings.milvus_collection
        milvus_storage = MilvusStorage.from_settings(settings)

        try:
            # Collection 不存在时，根据当前向量维度创建 Schema 和索引。
            with _collection_init_lock:
                milvus_storage.ensure_chunks_collection(collection_name, dense_dimension)

            # 同一个 source_id 先删除旧切片，再写入本次完整切片。
            inserted_count = milvus_storage.replace_source_chunks(
                collection_name,
                source_id,
                chunks,
            )
        finally:
            # 当前节点每次都会创建客户端，执行结束后需要主动关闭连接。
            milvus_storage.close()

        return {
            "inserted_count": inserted_count,
            "collection_name": collection_name,
        }
