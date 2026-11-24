"""在服务端绑定的问答尝试中运行两项只读知识工具。"""
from copy import deepcopy

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select
from typing import Annotated

from app.errors import ExternalServiceError
from app.integrations.models import create_chat_model, hyde_request_options
from app.models import Chunk, Revision
from app.query_access import revision_scope
from app.query_result import decide_result
from app.query_service import append_attempt_evidence, authorize_attempt
from app.workflows.query.agent_budget import AgentBudget, input_size
from app.workflows.query.graph import QueryGraphRunner


class SearchKnowledge(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    subquestion_id: Annotated[str, StringConstraints(pattern=r"^q[1-3]$")]


class ReadContext(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    anchor_ref: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    before: int = Field(default=1, ge=0, le=2)
    after: int = Field(default=1, ge=0, le=2)


def _visible_hits(hits):
    visible, accepted = [], []
    for hit in hits:
        public = {"reference": hit["chunk_id"], "title": hit["file_title"],
                  "section": hit["title_path"], "text": hit["content"]}
        if input_size([*visible, public]) > 7000:
            continue  # 保留完整引用片段，避免截断后改变含义。
        visible.append(public)
        accepted.append(hit)
    return visible, accepted


class AgentTools:
    def __init__(self, sessions, settings, task_id, attempt_id, *, budget=None, subquestion_ids=("q1",), phase=None):
        self.sessions, self.settings = sessions, settings
        self.task_id, self.attempt_id = task_id, attempt_id
        self.budget = budget if budget is not None else AgentBudget()
        self.subquestion_ids = frozenset(subquestion_ids)
        self.phase = phase or (lambda _step: None)
        self._rerank_call = None
        self.runner = QueryGraphRunner(sessions, settings, agent=self)

    def check(self, db):
        return authorize_attempt(db, self.task_id, self.attempt_id)

    def record_diagnostic(self, stage, code, action, *, fields=(), protocol=None):
        with self.sessions() as db:
            _, turn, _ = self.check(db)
            audit = deepcopy(turn.retrieval_audit)
            audit.setdefault("agent_diagnostics", []).append({
                "stage": stage, "code": code, "action": action, "fields": list(fields),
                "decision_number": self.budget.decisions, "tool_count": self.budget.tools,
                **({"protocol": protocol} if protocol is not None else {}),
            })
            turn.retrieval_audit = audit
            db.commit()

    def remember_history(self, history_ids):
        with self.sessions() as db:
            _, turn, user = self.check(db)
            append_attempt_evidence(db, turn, user, history_turn_ids=history_ids)
            db.commit()

    def before_rerank(self, query, hits):
        self._remember(hits)
        timeout, self._rerank_call = self.budget.start_model("rerank", [(query, hit["content"]) for hit in hits], 0)
        return timeout

    def limit_rerank(self, query, candidates):
        selected = []
        for candidate in candidates:
            payload = [(query, hit["content"]) for hit in [*selected, candidate]]
            if input_size(payload) <= self.budget.input_limit:
                selected.append(candidate)
        return selected

    def record_rerank_usage(self, usage):
        if self._rerank_call is not None:
            self._rerank_call["usage"] = usage

    def invoke_hyde(self, messages):
        with self.sessions() as db:
            self.check(db)
        from openai import APIError

        model = create_chat_model(self.settings)
        timeout, call = self.budget.start_model("hyde", messages, 384)
        try:
            response = model.invoke(messages, max_tokens=384, timeout=timeout,
                                    **hyde_request_options(self.settings))
        except APIError:
            raise ExternalServiceError("HyDE模型调用失败", code="QUERY_MODEL_REQUEST") from None
        call["usage"] = getattr(response, "usage_metadata", None)
        reason = (getattr(response, "response_metadata", None) or {}).get("finish_reason")
        if reason in {"stop", "length", "content_filter", "tool_calls"}:
            call["finish_reason"] = reason
        return response.content, call["usage"]

    def _remember(self, hits):
        with self.sessions() as db:
            _, turn, user = self.check(db)
            expected = {hit["chunk_id"]: hit for hit in hits}
            append_attempt_evidence(db, turn, user, expected, expected=expected)
            db.commit()

    def search_knowledge(self, question, subquestion_id):
        request = SearchKnowledge(question=question, subquestion_id=subquestion_id)
        if request.subquestion_id not in self.subquestion_ids:
            raise HTTPException(422, "子问题不属于本次问答")
        self.budget.use_tool()
        self.phase("searching")
        with self.sessions() as db:
            _, _, user = self.check(db)
            allowed, denied = revision_scope(db, user)
        state = self.runner.graph.invoke({
            "task_id": self.task_id, "attempt_id": self.attempt_id, "original_query": request.question,
            "rewritten_query": request.question, "history": [], "warnings": [],
            "allowed_revisions": allowed, "denied_revisions": denied,
        })
        self.budget.remaining()
        hits = state["reranked_chunks"]
        visible, accepted = _visible_hits(hits)
        truncated = len(accepted) != len(hits) or state["retrieval_audit"].get("candidate_budget_limited", False)
        with self.sessions() as db:
            _, turn, user = self.check(db)
            expected = {hit["chunk_id"]: hit for hit in accepted}
            append_attempt_evidence(db, turn, user, expected, expected=expected)
            audit = deepcopy(turn.retrieval_audit)
            facts = state["retrieval_audit"]
            result = "indeterminate" if truncated else decide_result(db, user, facts, bool(accepted))
            audit.setdefault("agent_searches", []).append({
                "subquestion_id": request.subquestion_id, "result_state": result, "facts": facts,
                "references": list(expected), "warnings": state["warnings"], "limited": truncated,
            })
            audit["agent_anchors"] = list(dict.fromkeys([*audit.get("agent_anchors", []), *expected]))
            turn.retrieval_audit = audit
            db.commit()
        return {"status": "limited" if truncated else "ok" if visible else "empty", "items": visible}

    def read_context(self, anchor_ref, before=1, after=1):
        request = ReadContext(anchor_ref=anchor_ref, before=before, after=after)
        self.budget.use_tool()
        self.phase("reading_context")
        with self.sessions() as db:
            _, turn, user = self.check(db)
            if request.anchor_ref not in turn.retrieval_audit.get("agent_anchors", []):
                raise HTTPException(404, "上下文锚点不存在")
            anchor = db.get(Chunk, request.anchor_ref)
            revision = db.get(Revision, anchor.revision_id)
            rows = db.scalars(select(Chunk).where(
                Chunk.revision_id == revision.id, Chunk.id != anchor.id,
                Chunk.chunk_index.between(anchor.chunk_index - before, anchor.chunk_index + after),
            ).order_by(Chunk.chunk_index))
            hits = [{"chunk_id": row.id, "revision_id": revision.id, "unit_id": revision.unit_id,
                     "content_hash": row.content_hash, "file_title": revision.file_title,
                     "title_path": row.title_path, "content": row.content} for row in rows]
            visible, accepted = _visible_hits(hits)
            expected = {hit["chunk_id"]: hit for hit in accepted}
            append_attempt_evidence(db, turn, user, expected, expected=expected)
            db.commit()
        return {"status": "limited" if len(accepted) != len(hits) else "ok" if visible else "empty", "items": visible}
