"""无会话、无生成步骤的受限原文检索；供已有 query Worker 执行。"""
from time import time

from fastapi import HTTPException

from app.errors import AppError
from app.knowledge import readable
from app.models import Chunk, KnowledgeUnit, Revision
from app.operations_model_config import resolve_model_settings
from app.query_access import chunk_matches, query_user
from app.workflows.query.search import hybrid_hits
from app.integrations.rerank import rerank_texts
from app.workflows.query.agent_budget import AgentBudgetExceeded


def failure(code, status, message):
    return AppError(code=code, http_status=status, message=message)


def authorize_scope(db, user_id, token_version, scope):
    try:
        user = query_user(db, user_id, token_version)
    except HTTPException as exc:
        raise failure("UNAUTHENTICATED" if exc.status_code == 401 else "FORBIDDEN",
                      exc.status_code, "登录或问答权限已失效") from None
    units = {}
    for item in scope:
        unit = db.get(KnowledgeUnit, item["unit_id"])
        rev = db.get(Revision, item["revision_id"])
        if not (unit and rev and rev.unit_id == unit.id and unit.active_revision_id == rev.id
                and rev.status == "ready" and readable(db, user, unit)):
            # 不区分不存在/无权/旧版本，避免枚举其他用户的资料。
            raise failure("SCOPE_INVALID", 409, "指定资料范围不可用，请核对当前授权及发布修订")
        units[unit.id] = (unit, rev)
    if not units:
        raise failure("SCOPE_INVALID", 409, "检索范围不能为空")
    return units


def resolve_hits(db, units, hits):
    result = []
    for hit in hits:
        pair = units.get(hit["unit_id"])
        chunk = db.get(Chunk, hit["chunk_id"])
        if not pair or pair[1].id != hit["revision_id"] or not chunk_matches(
                chunk, hit["revision_id"], hit["content_hash"]):
            raise failure("DEPENDENCY_UNAVAILABLE", 503, "检索索引与当前正文不一致")
        unit, revision = pair
        result.append({"chunk_id": chunk.id, "unit_id": unit.id, "revision_id": revision.id,
                       "document_name": unit.title, "title_path": chunk.title_path,
                       "text": chunk.content, "content_sha256": chunk.content_hash,
                       "source_locator": {"kind": "knowledge_chunk", "unit_id": unit.id,
                                          "revision_id": revision.id, "chunk_id": chunk.id,
                                          "chunk_index": chunk.chunk_index},
                       "synthetic": unit.synthetic, "rule_version": None,
                       "score": hit.get("rerank_score"), "score_type": "rerank_relevance",
                       "hybrid_score": hit["score"]})
    return result


def retrieve(sessions, settings, payload, remaining):
    """只通过 dense+sparse 混合召回和重排；不触发 rewrite/HyDE/FAQ/answer。"""
    remaining()
    with sessions() as db:
        units = authorize_scope(db, payload["user_id"], payload["token_version"], payload["scope"])
        revisions = [rev.id for _, rev in units.values()]
        effective = resolve_model_settings(db, settings, "rerank")
    hits, _ = hybrid_hits(effective, payload["query"], revisions, remaining=remaining)
    remaining()
    with sessions() as db:
        units = authorize_scope(db, payload["user_id"], payload["token_version"], payload["scope"])
        candidates = resolve_hits(db, units, hits)
    scores = rerank_texts(payload["query"], [item["text"] for item in candidates], effective,
                          before_request=lambda: min(30, remaining())) if candidates else []
    selected = [{**hits[index], "rerank_score": score}
                for index, score in sorted(scores, key=lambda item: item[1], reverse=True)
                if score >= effective.rerank_min_score][:payload["top_k"]]
    remaining()
    with sessions() as db:
        units = authorize_scope(db, payload["user_id"], payload["token_version"], payload["scope"])
        resolve_hits(db, units, selected)
    # Redis 仅保存定位和分数；API 出口再次读取当前授权及原文，不缓存正文。
    return selected


def execute_retrieval(sessions, settings, redis, payload):
    from app.retrieval_transport import keys
    live_key, result_key = keys(payload["request_id"])

    def remaining():
        seconds = payload["deadline"] - time()
        if seconds <= 0 or not redis.exists(live_key):
            raise failure("RETRIEVAL_TIMEOUT", 504, "检索超时，请稍后重试")
        return seconds

    # 过期排队请求不加载模型，不执行外部调用。
    if payload["deadline"] <= time() or not redis.exists(live_key):
        return
    try:
        hits = retrieve(sessions, settings, payload, remaining)
        result = {"hits": hits}
    except AgentBudgetExceeded:
        result = {"error": {"code": "RETRIEVAL_TIMEOUT", "http_status": 504,
                            "message": "剩余检索时间不足，请稍后重试"}}
    except AppError as exc:
        # 底层502统一映射依赖不可用，不能当作空检索结果。
        result = {"error": {"code": exc.code if exc.http_status in (401, 403, 409, 504) else "DEPENDENCY_UNAVAILABLE",
                            "http_status": exc.http_status if exc.http_status in (401, 403, 409, 504) else 503,
                            "message": exc.message if exc.http_status in (401, 403, 409, 504) else "检索依赖暂时不可用"}}
    except Exception:
        result = {"error": {"code": "DEPENDENCY_UNAVAILABLE", "http_status": 503,
                            "message": "检索依赖暂时不可用"}}
    if redis.exists(live_key):
        import json
        redis.set(result_key, json.dumps(result, ensure_ascii=False), ex=90)
