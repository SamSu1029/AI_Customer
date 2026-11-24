"""历史改写、并行召回、RRF和重排节点。"""
import json
from sqlalchemy.orm import load_only

from app.errors import ExternalServiceError
from app.integrations.models import hyde_request_options, invoke_chat
from app.integrations.rerank import rerank_texts
from app.knowledge import readable
from app.models import Chunk, KnowledgeUnit, QueryTurn, Revision
from app.query_access import chunk_matches, evidence_available, recent_history, revision_scope
from app.query_service import active_query
from app.workflows.query.base import NodeBase
from app.workflows.query.prompts import HYDE_SYSTEM_PROMPT, REWRITE_SYSTEM_PROMPT
from app.workflows.query.search import HIT_FIELDS, hybrid_hits
from app.workflows.query.state import QueryState


def _history_for_prompt(rows):
    # UTF-8序列化字节预算，覆盖多字节中文和转义。只保留最近的完整轮次片段。
    history = []
    for row in reversed(rows):
        item = {"turn_id": row["turn_id"], "question": row["question"][:1000],
                "answer": (row["answer"] or "")[:1000]}
        candidate = [item, *history]
        if len(json.dumps(candidate, ensure_ascii=False).encode("utf-8")) > 8000:
            break
        history = candidate
    return history


class LoadContextAndRewrite(NodeBase):
    name = "load_context_and_rewrite"

    def __init__(self, sessions, settings):
        self.sessions = sessions
        self.settings = settings

    def process(self, state: QueryState):
        with self.sessions() as db:
            _, turn, user = active_query(db, state["task_id"], state["attempt_id"])
            question = turn.question
            allowed, denied = revision_scope(db, user)
            history = _history_for_prompt(recent_history(db, user, turn.conversation_id,
                                                         exclude_task_id=turn.task_id)) if allowed else []

        rewrite, usage, warnings = question, None, []
        if history:
            messages = [{"role": "system", "content": REWRITE_SYSTEM_PROMPT},
                        {"role": "user", "content": json.dumps({
                            "history": [{"question": h["question"], "answer": h["answer"]} for h in history],
                            "question": question,
                        }, ensure_ascii=False)}]
            try:
                text, usage = invoke_chat(self.settings, messages, max_tokens=384)
                if not isinstance(text, str) or not text.strip():
                    raise ExternalServiceError("改写模型返回无效文本", code="QUERY_REWRITE_RESPONSE")
                rewrite = text.strip()
            except ExternalServiceError as error:
                if error.code == "QUERY_MODEL_CONFIG":
                    raise
                warnings.append(error.code)

            # 改写期间可能发生撤权或发布切换。先复核改写的依赖，再取两路共用的范围。
            with self.sessions() as db:
                _, turn, user = active_query(db, state["task_id"], state["attempt_id"])
                _check_history(db, user, turn, history)
                allowed, denied = revision_scope(db, user)

        return {"original_query": question, "rewritten_query": rewrite, "history": history,
                "allowed_revisions": allowed, "denied_revisions": denied,
                "rewrite_usage": usage, "rewrite_attempted": bool(history), "warnings": warnings}


def _check_history(db, user, turn, history):
    for item in history:
        previous = db.get(QueryTurn, item["turn_id"])
        if (not previous or previous.conversation_id != turn.conversation_id or previous.status != "completed"
                or not evidence_available(db, user, previous)):
            raise ExternalServiceError("历史回答依据已失效", code="QUERY_HISTORY_CHANGED")


class SearchMilvus(NodeBase):
    name = "search_milvus"

    def __init__(self, settings, agent=None):
        self.settings = settings
        self.agent = agent

    def process(self, state: QueryState):
        options = {"probe_revisions": state["denied_revisions"]}
        if self.agent is not None:
            options.update(remaining=self.agent.budget.remaining)
        direct, restricted = hybrid_hits(self.settings, state["rewritten_query"], state["allowed_revisions"], **options)
        return {"direct_chunks": direct, "restricted_probe": restricted}


class SearchHyde(NodeBase):
    name = "search_hyde"

    def __init__(self, sessions, settings, agent=None):
        self.sessions = sessions
        self.settings = settings
        self.agent = agent

    def process(self, state: QueryState):
        if not state["allowed_revisions"]:
            return {"hyde_chunks": [], "hyde_usage": None, "hyde_warning": None, "hyde_attempted": False}
        with self.sessions() as db:
            _, turn, user = active_query(db, state["task_id"], state["attempt_id"])
            _check_history(db, user, turn, state["history"])

        usage = None
        try:
            messages = [{"role": "system", "content": HYDE_SYSTEM_PROMPT},
                        {"role": "user", "content": state["rewritten_query"]}]
            if self.agent is not None:
                text, usage = self.agent.invoke_hyde(messages)
            else:
                text, usage = invoke_chat(self.settings, messages, max_tokens=384,
                                          **hyde_request_options(self.settings))
            if not isinstance(text, str) or not text.strip():
                raise ExternalServiceError("HyDE模型返回无效文本", code="QUERY_HYDE_RESPONSE")
            limits = {"remaining": self.agent.budget.remaining} if self.agent is not None else {}
            hits, _ = hybrid_hits(self.settings, state["rewritten_query"] + "\n" + text.strip()[:200],
                                  state["allowed_revisions"], **limits)
            return {"hyde_chunks": hits, "hyde_usage": usage, "hyde_warning": None, "hyde_attempted": True}
        except ExternalServiceError as error:
            return {"hyde_chunks": [], "hyde_usage": usage, "hyde_warning": error.code,
                    "hyde_attempted": error.code != "QUERY_MODEL_CONFIG"}


class FuseRRF(NodeBase):
    name = "fuse_rrf"

    def process(self, state: QueryState):
        fused = {}
        for branch in (state["direct_chunks"], state["hyde_chunks"]):
            for rank, hit in enumerate(branch, start=1):
                entry = fused.setdefault(hit["chunk_id"], {**hit, "score": 0.0})
                if any(hit[field] != entry[field] for field in HIT_FIELDS):
                    raise ExternalServiceError("两路索引切片标识不一致", code="QUERY_INDEX_MISMATCH")
                entry["score"] += 1 / (60 + rank)
        warnings = [*state["warnings"], *([state["hyde_warning"]] if state["hyde_warning"] else [])]
        return {"retrieved_chunks": sorted(fused.values(), key=lambda hit: hit["score"], reverse=True)[:10],
                "warnings": warnings}


def _resolve_candidates(db, user, hits):
    allowed, blocked = [], []
    for hit in hits:
        rev = db.get(Revision, hit["revision_id"], options=[load_only(Revision.id, Revision.unit_id, Revision.status)])
        unit = db.get(KnowledgeUnit, hit["unit_id"])
        if not rev or not unit or rev.unit_id != unit.id:
            raise ExternalServiceError("索引版本与业务数据不一致", code="QUERY_INDEX_MISMATCH")
        if rev.id != unit.active_revision_id or not readable(db, user, unit):
            blocked.append(hit)
            continue
        # 命中只提供标识，正文和标题以PG为准。
        chunk = db.get(Chunk, hit["chunk_id"])
        if not chunk_matches(chunk, rev.id, hit["content_hash"]):
            raise ExternalServiceError("索引切片与业务数据不一致", code="QUERY_INDEX_MISMATCH")
        allowed.append({**hit, "content": chunk.content, "title_path": chunk.title_path,
                        "file_title": rev.file_title, "chunk_index": chunk.chunk_index})
    return allowed, blocked


class Rerank(NodeBase):
    name = "rerank"

    def __init__(self, sessions, settings, record_usage=None, agent=None):
        self.sessions = sessions
        self.settings = settings
        self.record_usage = record_usage
        self.agent = agent

    def process(self, state: QueryState):
        with self.sessions() as db:
            _, turn, user = active_query(db, state["task_id"], state["attempt_id"])
            _check_history(db, user, turn, state["history"])
            candidates, blocked = _resolve_candidates(db, user, state["retrieved_chunks"])
        candidate_budget_limited = False
        if self.agent is not None:
            selected = self.agent.limit_rerank(state["rewritten_query"], candidates)
            candidate_budget_limited = len(selected) != len(candidates)
            candidates = selected
        ranked, scores = [], []
        if candidates:
            query = state["rewritten_query"]
            options = {"record_usage": self.record_usage}
            if self.agent is not None:
                options.update(record_usage=self.agent.record_rerank_usage,
                               before_request=lambda: self.agent.before_rerank(query, candidates))
            scores = rerank_texts(query, [hit["content"] for hit in candidates], self.settings, **options)
            with self.sessions() as db:
                _, turn, user = active_query(db, state["task_id"], state["attempt_id"])
                _check_history(db, user, turn, state["history"])
                current, newly_blocked = _resolve_candidates(db, user, candidates)
                if newly_blocked:
                    raise ExternalServiceError("检索依据在重排期间失效", code="QUERY_SCOPE_CHANGED")
            ranked = [{**current[index], "rerank_score": score}
                      for index, score in sorted(scores, key=lambda item: item[1], reverse=True)
                      if score >= self.settings.rerank_min_score][:self.settings.rerank_top_k]
        return {"reranked_chunks": ranked, "retrieval_audit": {
            "direct": state["direct_chunks"], "hyde": state["hyde_chunks"],
            "allowed": [{field: hit[field] for field in HIT_FIELDS} for hit in candidates],
            "blocked": [*state["restricted_probe"]["hits"], *blocked],
            "restricted_probe": state["restricted_probe"],
            "authorized_uncertain": bool(state["warnings"] or blocked or candidate_budget_limited),
            "candidate_budget_limited": candidate_budget_limited,
            "authorization_changed": bool(blocked),
            "best_scores": {
                "direct_weighted_hybrid": max((hit["score"] for hit in state["direct_chunks"]), default=None),
                "authorized_rerank": max((score for _, score in scores), default=None),
                "restricted_cosine": max((hit["score"] for hit in state["restricted_probe"]["hits"]), default=None),
            },
        }}
