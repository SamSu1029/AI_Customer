"""按同一版本过滤条件执行 BGE-M3 稠密/稀疏混合检索。"""
import json
from math import isfinite

from app.errors import ExternalServiceError

HIT_FIELDS = ["chunk_id", "unit_id", "revision_id", "content_hash"]
PROBE_LIMIT = 3


def _probe(settings, storage, dense, revisions, remaining=None):
    threshold = settings.restricted_cosine_threshold
    audit = {"score_type": "cosine", "rule": "direct_dense_cosine_gte", "threshold": threshold,
             "limit": PROBE_LIMIT, "scope": list(revisions), "state": "not_needed", "hits": [], "qualified": []}
    if not revisions:
        return audit
    from pymilvus.exceptions import MilvusException

    try:
        groups = storage.search_dense_cosine(collection_name=settings.milvus_collection, data=dense,
                                             filter_expr="revision_id in " + json.dumps(revisions),
                                             limit=PROBE_LIMIT, output_fields=HIT_FIELDS,
                                             timeout=min(15, remaining()) if remaining else None)
        audit["hits"] = _parse_hits(groups, revisions, cosine=True)
    except (MilvusException, OSError, ExternalServiceError):
        return {**audit, "state": "unavailable"}
    if threshold is None:
        return {**audit, "state": "uncalibrated"}
    return {**audit, "state": "threshold_applied",
            "qualified": [hit for hit in audit["hits"] if hit["score"] >= threshold]}


def hybrid_hits(settings, query, allowed_revisions, *, probe_revisions=(), remaining=None):
    """只取标识和分数，不从索引取正文。受限探测限于显式版本集合。"""
    if not allowed_revisions and not probe_revisions:
        return [], _probe(settings, None, None, ())
    from app.integrations.embedding import get_bge_m3_embedding
    from app.integrations.milvus import MilvusStorage
    from pymilvus.exceptions import MilvusException

    if remaining:
        remaining()
    try:
        vectors = get_bge_m3_embedding([query])
        if len(vectors["dense"]) != 1 or not vectors["dense"][0] or len(vectors["sparse"]) != 1:
            raise ValueError("invalid query vectors")
    except Exception:
        raise ExternalServiceError("问题向量化失败", code="QUERY_EMBEDDING_ERROR") from None

    if remaining and remaining() < 15:
        from app.workflows.query.agent_budget import AgentBudgetExceeded
        raise AgentBudgetExceeded("剩余时间不足以建立索引连接")
    try:
        storage = MilvusStorage.from_settings(settings)
        try:
            allowed = _search(storage, settings.milvus_collection, vectors, allowed_revisions, 10, remaining)
            restricted = _probe(settings, storage, vectors["dense"], probe_revisions, remaining)
            return allowed, restricted
        finally:
            storage.close()
    except (MilvusException, OSError):
        raise ExternalServiceError("知识检索服务暂时不可用", code="QUERY_INDEX_REQUEST") from None


def _search(storage, collection, vectors, revisions, limit, remaining=None):
    if not revisions:
        return []
    expr = "revision_id in " + json.dumps(revisions)
    requests = storage.create_search_request(
        dense_data=vectors["dense"], sparse_data=vectors["sparse"], dense_anns_field="dense_vector",
        sparse_anns_field="sparse_vector", limit=limit, expr=expr,
    )
    groups = storage.search_hybird(collection_name=collection, reqs=requests, ranker=(0.8, 0.2),
                                   limit=limit, output_fields=HIT_FIELDS,
                                   timeout=min(15, remaining()) if remaining else None)
    return _parse_hits(groups, revisions)


def _parse_hits(groups, revisions, *, cosine=False):
    hits = {}
    try:
        for row in groups[0] if groups else []:
            hit = {field: row["entity"][field] for field in HIT_FIELDS}
            score = float(row["distance"])
            if any(not isinstance(value, str) or not value for value in hit.values()) or not isfinite(score):
                raise ValueError("invalid hit")
            if hit["revision_id"] not in revisions or (cosine and not -1 <= score <= 1):
                raise ValueError("hit outside revision filter")
            hits.setdefault(hit["chunk_id"], {**hit, "score": score})
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ExternalServiceError("检索索引返回无效切片", code="QUERY_INDEX_RESPONSE") from None
    return list(hits.values())
