"""Milvus 向量数据库客户端。"""

import json
import logging
from typing import Any

from pymilvus import AnnSearchRequest, DataType, MilvusClient, WeightedRanker

from app.config import Settings
from app.errors import ExternalServiceError
from pymilvus.exceptions import MilvusException

logger = logging.getLogger(__name__)


class MilvusStorage:
    """提供 Milvus 连接、Collection 初始化和文档切片写入能力。"""

    def __init__(self, client: MilvusClient) -> None:
        self._client = client

    @classmethod
    def from_settings(cls, settings: Settings) -> "MilvusStorage":
        """根据统一配置创建 Milvus 客户端。"""

        return cls(MilvusClient(uri=settings.milvus_uri, timeout=15))

    def ping(self) -> None:
        """通过读取 Collection 列表验证服务连通性。"""

        try:
            self._client.list_collections()
        except Exception as error:
            logger.exception("Milvus 连接检查失败")
            raise ExternalServiceError(
                "Milvus 暂时不可用",
                code="MILVUS_ERROR",
            ) from error

    def close(self) -> None:
        """关闭 Milvus 客户端连接。"""

        self._client.close()

    def ensure_chunks_collection(
        self,
        collection_name: str,
        dense_dimension: int,
    ) -> None:
        """确保文档切片 Collection 存在，不存在时创建 Schema 和索引。"""

        try:
            # 已有 Collection 直接复用，避免重复创建。
            if self._client.has_collection(collection_name):
                return

            # 主键 id 由 Milvus 自动生成；关闭动态字段，防止未定义字段被误写入。
            schema = self._client.create_schema(
                auto_id=False,
                enable_dynamic_field=False,
            )

            schema.add_field(
                field_name="chunk_id", datatype=DataType.VARCHAR,
                max_length=64, is_primary=True,
            ).add_field(
                field_name="source_id",
                datatype=DataType.VARCHAR,
                max_length=64,
            ).add_field(
                field_name="chunk_index",
                datatype=DataType.INT64,
            ).add_field(
                # 文档名称以及切片所在的 Markdown 标题层级。
                field_name="file_title",
                datatype=DataType.VARCHAR,
                max_length=512,
            ).add_field(
                field_name="title_path",
                datatype=DataType.ARRAY,
                element_type=DataType.VARCHAR,
                max_capacity=6,
                max_length=512,
            ).add_field(
                # 切片正文。
                field_name="content",
                datatype=DataType.VARCHAR,
                max_length=65535,
            ).add_field(
                # MinIO 中的原文和相关图片对象路径，用于答案溯源。
                field_name="original_object_key",
                datatype=DataType.VARCHAR,
                max_length=2048,
            ).add_field(
                field_name="image_object_keys",
                datatype=DataType.ARRAY,
                element_type=DataType.VARCHAR,
                max_capacity=64,
                max_length=2048,
            ).add_field(
                # BGE-M3 生成的稠密向量和稀疏向量，用于后续混合检索。
                field_name="dense_vector",
                datatype=DataType.FLOAT_VECTOR,
                dim=dense_dimension,
            ).add_field(
                field_name="sparse_vector",
                datatype=DataType.SPARSE_FLOAT_VECTOR,
            )

            for name, size in (("unit_id", 36), ("revision_id", 36), ("content_hash", 64)):
                schema.add_field(field_name=name, datatype=DataType.VARCHAR, max_length=size)
            index_params = self._client.prepare_index_params()

            # 稠密向量使用余弦相似度进行语义检索。
            index_params.add_index(
                field_name="dense_vector",
                index_type="IVF_FLAT",
                metric_type="COSINE",
                params={
                    "nlist": 128,
                },
            )

            # 稀疏向量使用内积进行关键词检索。
            index_params.add_index(
                field_name="sparse_vector",
                index_type="SPARSE_INVERTED_INDEX",
                metric_type="IP",
                params={
                    "inverted_index_algo": "DAAT_MAXSCORE",
                },
            )

            # 创建 Collection 时一并创建上面定义的两种向量索引。
            self._client.create_collection(
                collection_name=collection_name,
                schema=schema,
                index_params=index_params,
                consistency_level="Strong",
            )

            logger.info(
                f"Milvus Collection 创建完成 "
                f"collection={collection_name} "
                f"dense_dimension={dense_dimension}"
            )

        except Exception as error:
            logger.exception(
                f"初始化 Milvus Collection 失败 collection={collection_name}"
            )
            raise ExternalServiceError(
                "初始化 Milvus Collection 失败",
                code="MILVUS_ERROR",
            ) from error

    def replace_source_chunks(self, collection_name, source_id, chunks):
        """冻结版本按稳定主键upsert；不删除其他版本或当前已发布索引。"""
        fields = ("chunk_id", "source_id", "chunk_index", "file_title", "title_path", "content",
                  "original_object_key", "image_object_keys", "dense_vector", "sparse_vector",
                  "unit_id", "revision_id", "content_hash")
        rows = [{field: chunk[field] for field in fields} for chunk in chunks]
        self._client.load_collection(collection_name=collection_name)
        for offset in range(0, len(rows), 100):
            self._client.upsert(collection_name=collection_name, data=rows[offset:offset+100])
        found = self._client.query(collection_name=collection_name,
                    filter="source_id == " + json.dumps(source_id),
                    output_fields=["chunk_id", "content_hash"], limit=10001, consistency_level="Strong")
        if {r["chunk_id"]:r["content_hash"] for r in found} != {r["chunk_id"]:r["content_hash"] for r in rows}:
            raise ExternalServiceError("索引核验失败", code="INDEX_MANIFEST_MISMATCH")
        return len(rows)

    @staticmethod
    def create_search_request(
        dense_data,
        sparse_data,
        dense_anns_field,
        sparse_anns_field,
        dense_param=None,
        sparse_param=None,
        limit=10,
        expr=None,
    ):

        if dense_param is None:
            dense_param = {
                "metric_type": "COSINE",
            }
        if sparse_param is None:
            sparse_param = {
                "metric_type": "IP",
            }
        dense_req = AnnSearchRequest(
            data=dense_data,
            anns_field=dense_anns_field,
            param=dense_param,
            limit=limit,
            expr=expr,
        )
        sparse_req = AnnSearchRequest(
            data=sparse_data,
            anns_field=sparse_anns_field,
            param=sparse_param,
            limit=limit,
            expr=expr,
        )
        return [dense_req, sparse_req]

    def search_hybird(
        self,
        collection_name,
        reqs,
        ranker=(0.5, 0.5),
        limit=10,
        output_fields=None,
        timeout=None,
    ):
        """执行 Dense/Sparse 加权混合检索。"""

        weight_ranker = WeightedRanker(*ranker)

        try:
            limits = {"timeout": timeout} if timeout is not None else {}
            return self._client.hybrid_search(
                collection_name=collection_name,
                reqs=reqs,
                ranker=weight_ranker,
                limit=limit,
                output_fields=output_fields,
                **limits,
            )
        except MilvusException as error:
            logger.exception(
                f"Milvus 混合检索失败 collection={collection_name}"
            )
            raise ExternalServiceError(
                "知识检索服务暂时不可用",
                code="MILVUS_SEARCH_ERROR",
            ) from error

    def search_dense_cosine(self, *, collection_name, data, filter_expr, limit, output_fields, timeout=None):
        """受限相关性探测使用原始稠密COSINE分数，不经加权融合。"""
        if not filter_expr:
            raise ValueError("dense probe requires a revision filter")
        limits = {"timeout": timeout} if timeout is not None else {}
        return self._client.search(collection_name=collection_name, data=data, anns_field="dense_vector",
                                   filter=filter_expr, limit=limit, output_fields=output_fields,
                                   search_params={"metric_type": "COSINE"}, **limits)

    def get_chunks_by_ids(
        self,
        *,
        collection_name: str,
        chunk_ids: list[str],
    ) -> list[dict[str, Any]]:
        """按 ID 读取完整证据切片，去重并保持输入顺序。"""
        ids = list(dict.fromkeys(chunk_ids))
        if not ids:
            return []

        try:
            chunks = self._client.query(
                collection_name=collection_name,
                filter="chunk_id in " + json.dumps(ids),
                output_fields=[
                    "chunk_id",
                    "source_id",
                    "chunk_index",
                    "file_title",
                    "title_path",
                    "content",
                    "original_object_key",
                    "image_object_keys",
                ],
                # 多取一条，避免重复记录被字典静默覆盖。
                limit=len(ids) + 1,
            )
        except MilvusException as error:
            raise ExternalServiceError(
                "Milvus 原文切片读取失败",
                code="MILVUS_CHUNK_READ_ERROR",
            ) from error

        by_id = {chunk["chunk_id"]: chunk for chunk in chunks}

        if len(by_id) != len(chunks):
            raise ExternalServiceError(
                "Milvus 存在重复切片标识",
                code="MILVUS_DUPLICATE_CHUNK",
            )

        if any(chunk_id not in by_id for chunk_id in ids):
            raise ExternalServiceError(
                "部分原文切片已不存在",
                code="MILVUS_CHUNK_MISSING",
            )

        return [by_id[chunk_id] for chunk_id in ids]

    def get_source_chunks(
        self,
        *,
        collection_name: str,
        source_id: str,
    ) -> list[dict[str, Any]]:
        """完整读取指定来源的切片，不受单次 query 的条数限制。"""
        iterator = None
        chunks = []

        try:
            iterator = self._client.query_iterator(
                collection_name=collection_name,
                filter="source_id == " + json.dumps(source_id),
                output_fields=[
                    "chunk_id",
                    "source_id",
                    "chunk_index",
                    "file_title",
                    "title_path",
                    "content",
                    "original_object_key",
                    "image_object_keys",
                ],
                batch_size=100,
                limit=-1,
            )

            try:
                while True:
                    batch = iterator.next()
                    if not batch:
                        break
                    chunks.extend(batch)
            finally:
                iterator.close()

        except MilvusException as error:
            raise ExternalServiceError(
                "读取来源切片失败",
                code="MILVUS_SOURCE_READ_ERROR",
            ) from error

        if any(chunk["source_id"] != source_id for chunk in chunks):
            raise ExternalServiceError(
                "返回切片的来源不一致",
                code="MILVUS_SOURCE_MISMATCH",
            )

        ids = [chunk["chunk_id"] for chunk in chunks]
        if len(ids) != len(set(ids)):
            raise ExternalServiceError(
                "来源中存在重复切片标识",
                code="MILVUS_DUPLICATE_CHUNK",
            )

        return sorted(
            chunks,
            key=lambda chunk: (chunk["chunk_index"], chunk["chunk_id"]),
        )
