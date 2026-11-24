"""OPS-DIAG-01 expert r1: isolated synthetic mechanism/boundary checks only."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, select

from app import operations_diagnosis as ops
from app.errors import ExternalServiceError
from app.models import FaqEntry, KnowledgeSupplement, KnowledgeUnit, QueryTurn, Task
from app.workflows.query import agent_flow
from app.query_access import query_user
from app.workflows.query.agent_tools import SearchKnowledge
from test_query_retrieval import retrieval


@pytest.fixture
def diagnosis(retrieval, monkeypatch):
    sessions, settings, index, add_source, start = retrieval
    primary = add_source()
    secondary = add_source()
    admin_only = add_source(None)
    _, _, turn_id = start("虚构社团新人如何领取星币？")
    with sessions() as db:
        turn = db.get(QueryTurn, turn_id)
        turn.status = "completed"
        turn.retrieval_audit = {"result_state": "no_evidence"}
        db.commit()
    requests = []

    def hybrid(_settings, question, revisions, *, remaining):
        assert remaining() > 0
        assert admin_only[1] not in revisions
        requests.append(question)
        return [dict(index.rows[rev]["entity"], score=0.9) for rev in revisions if rev in index.rows], {}

    def rerank(question, texts, _settings, *, before_request, record_usage):
        assert before_request() > 0
        assert admin_only[3] not in texts
        record_usage({"total_tokens": 7})
        return [(idx, 0.99 if text == primary[3] else 0.1) for idx, text in enumerate(texts)]

    monkeypatch.setattr(ops, "hybrid_hits", hybrid)
    monkeypatch.setattr(ops, "rerank_texts", rerank)
    check = lambda db: query_user(db, "user-admin")
    return SimpleNamespace(sessions=sessions, settings=settings, turn_id=turn_id, check=check,
                           primary=primary, secondary=secondary, admin_only=admin_only, requests=requests)


def install_decisions(monkeypatch, choose):
    def action(tools, schema, stage, prompt, payload, *, action_schemas):
        with tools.sessions() as db:
            tools.check(db)
        tools.budget.start_model(stage, [payload, list(action_schemas)], 600)
        data = choose(deepcopy(payload), action_schemas)
        assert data["action"] in action_schemas
        selected = action_schemas[data["action"]]
        parsed = selected.model_validate({key: value for key, value in data.items() if key != "action"})
        return schema.model_validate({"action": data["action"], **parsed.model_dump()})
    monkeypatch.setattr(ops, "structured_action", action)


def finish(*, references=(), draft="none"):
    return {"action": "finish", "diagnosis": "retrieval_issue", "suggestion": "已找到授权资料，建议核对原检索。",
            "draft": draft, "title": "合成问题" if draft != "none" else "",
            "body": "依据合成资料的待审核回答" if draft != "none" else "", "references": list(references)}


def test_empty_search_is_visible_to_next_decision_and_normal_finish_is_not_saved(diagnosis, monkeypatch):
    original_hybrid = ops.hybrid_hits
    def hybrid(settings, question, revisions, **kwargs):
        return ([], {}) if question == "初始合成问法" else original_hybrid(settings, question, revisions, **kwargs)
    monkeypatch.setattr(ops, "hybrid_hits", hybrid)
    seen = []
    def choose(payload, schemas):
        seen.append(payload)
        if len(seen) == 1:
            assert set(schemas) == {"search"}
            return {"action": "search", "search": {"question": "初始合成问法", "subquestion_id": "q1"}}
        if len(seen) == 2:
            assert payload["tool_history"] == [{"action": "search", "question": "初始合成问法", "new_references": []}]
            assert payload["observations"] == []
            return {"action": "search", "search": {"question": "调整后的合成问法", "subquestion_id": "q1"}}
        assert payload["tool_history"][-1]["new_references"] == [diagnosis.primary[2]]
        return finish(references=[diagnosis.primary[2]], draft="faq")
    install_decisions(monkeypatch, choose)
    report, validate = ops.diagnose_gap(diagnosis.sessions, diagnosis.settings, diagnosis.check, diagnosis.turn_id)
    assert report["finish_reason"] == "model_finish" and report["agent_status"] == "completed"
    assert report["tools_used"] == 2 and report["diagnosis"] == "retrieval_issue"
    assert report["draft"]["kind"] == "faq"
    assert {ref["chunk_id"] for ref in report["dependencies"]} == {diagnosis.primary[2], diagnosis.secondary[2]}
    assert "合成问法" not in str(report["agent_execution"])
    with diagnosis.sessions() as db:
        assert validate(db)
        assert db.scalar(select(func.count()).select_from(FaqEntry)) == 0
        assert db.scalar(select(func.count()).select_from(KnowledgeSupplement)) == 0


def test_intersection_and_all_rerank_dependencies_are_rechecked(diagnosis):
    tools = ops.DiagnosisTools(diagnosis.sessions, diagnosis.settings, diagnosis.check, diagnosis.turn_id)
    tools.search(SearchKnowledge(question="合成问题", subquestion_id="q1"))
    assert set(tools.observations) == {diagnosis.primary[2]}
    assert set(tools.sources) == {diagnosis.primary[2], diagnosis.secondary[2]}
    with diagnosis.sessions() as db:
        db.get(KnowledgeUnit, diagnosis.secondary[0]).enabled = False
        db.commit()
    with pytest.raises(HTTPException) as revoked:
        tools.search(SearchKnowledge(question="下一次查证", subquestion_id="q1"))
    assert revoked.value.status_code == 403 and len(diagnosis.requests) == 1


def test_no_action_remains_explicit_single_search_degradation(diagnosis, monkeypatch):
    def no_action(*args, **kwargs):
        raise ExternalServiceError("合成无动作", code="QUERY_AGENT_NO_ACTION")
    monkeypatch.setattr(ops, "structured_action", no_action)
    report, _ = ops.diagnose_gap(diagnosis.sessions, diagnosis.settings, diagnosis.check, diagnosis.turn_id)
    assert report["finish_reason"] == "model_no_action" and report["agent_status"] == "degraded"
    assert report["tools_used"] == 1 and len(diagnosis.requests) == 1
    assert report["diagnosis"] == "uncertain" and report["draft"]["kind"] == "supplement"


def test_tool_budget_only_offers_finish_and_unfounded_faq_is_blocked(diagnosis, monkeypatch):
    def choose(payload, schemas):
        if payload["remaining_tools"]:
            return {"action": "search", "search": {"question": "合成查询", "subquestion_id": "q1"}}
        assert set(schemas) == {"finish"}
        return finish(draft="faq")
    install_decisions(monkeypatch, choose)
    report, _ = ops.diagnose_gap(diagnosis.sessions, diagnosis.settings, diagnosis.check, diagnosis.turn_id)
    assert report["tools_used"] == 4 and len(diagnosis.requests) == 4
    assert report["agent_execution"]["decisions"] == 5
    assert report["diagnosis"] == "uncertain" and report["draft"]["kind"] == "supplement"


def test_invalid_parameters_and_invented_reference_cannot_be_executed(diagnosis, monkeypatch):
    with pytest.raises(ValidationError):
        ops.NextAction(action="search", search=SearchKnowledge(question="合成问题", subquestion_id="q2"))
    with pytest.raises(ValidationError):
        ops.NextAction(action="context")
    def choose(payload, schemas):
        if not payload["tool_history"]:
            return {"action": "search", "search": {"question": "合成查询", "subquestion_id": "q1"}}
        return finish(references=["invented-reference"])
    install_decisions(monkeypatch, choose)
    with pytest.raises(ExternalServiceError) as invalid:
        ops.diagnose_gap(diagnosis.sessions, diagnosis.settings, diagnosis.check, diagnosis.turn_id)
    assert invalid.value.code == "OPS_DIAG_REFERENCE_UNKNOWN"


def test_real_shared_helper_accepts_nested_search_then_finish(diagnosis, monkeypatch):
    from langchain_core.messages import AIMessage
    calls = []
    class Model:
        def bind_tools(self, functions, **kwargs):
            assert kwargs["parallel_tool_calls"] is False
            self.functions = {item["function"]["name"]: item["function"]["parameters"] for item in functions}
            return self

        def invoke(self, messages, **kwargs):
            calls.append(self.functions)
            assert kwargs["max_tokens"] == 600 and 0 < kwargs["timeout"] <= 60
            if len(calls) == 1:
                assert self.functions["search"]["required"] == ["search"]
                args = {"search": {"question": "合成资料查询", "subquestion_id": "q1"}}
                action = "search"
            else:
                assert set(self.functions["finish"]["required"]) == {
                    "diagnosis", "suggestion", "draft", "title", "body", "references"}
                args = finish(references=[diagnosis.primary[2]])
                action = args.pop("action")
            return AIMessage(content="", tool_calls=[{"name": action, "args": args, "id": "synthetic"}],
                             response_metadata={"finish_reason": "tool_calls"})
    monkeypatch.setattr(agent_flow, "create_chat_model", lambda _: Model())
    report, _ = ops.diagnose_gap(diagnosis.sessions, diagnosis.settings, diagnosis.check, diagnosis.turn_id)
    assert report["finish_reason"] == "model_finish" and report["tools_used"] == 1 and len(calls) == 2


def test_failed_diagnosis_keeps_safe_protocol_without_model_text(diagnosis, monkeypatch):
    from app import operations_worker as worker
    task_id, attempt_id = str(uuid4()), str(uuid4())
    protocol = {"finish_reason": "length", "content_length": 91, "tool_call_count": 0,
                "invalid_tool_call_count": 1, "parse_error_type": "invalid_tool_call"}
    with diagnosis.sessions() as db:
        db.add(Task(id=task_id, attempt_id=attempt_id, owner_id="user-admin", owner_token_version=1,
                    kind="operations_gap_diagnosis", queue="hub_ingestion", idempotency_key=task_id,
                    result={"source_turn_id": diagnosis.turn_id, "gap_id": "synthetic-gap"}))
        db.commit()
    def failed(*args):
        raise ExternalServiceError("raw-response-must-not-leak", code="QUERY_AGENT_TRUNCATED",
                                   details={"protocol": protocol})
    monkeypatch.setattr(ops, "diagnose_gap", failed)
    monkeypatch.setattr(worker, "get_settings", lambda: diagnosis.settings)
    monkeypatch.setattr(worker, "resolve_model_settings", lambda db, settings, *args: settings)
    events = []
    publisher = SimpleNamespace(publish=lambda *args: events.append(args))
    worker._run_operations(diagnosis.sessions, publisher, task_id, attempt_id)
    with diagnosis.sessions() as db:
        task = db.get(Task, task_id)
        assert task.status == "failed" and task.result["agent_protocol"] == protocol
        assert "raw-response" not in str(task.result)
    assert events[-1][2] == "task_failed" and "raw-response" not in str(events)
