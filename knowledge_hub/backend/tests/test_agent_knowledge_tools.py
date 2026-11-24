import hashlib
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy import select

from app import query_service
from app.models import Chunk, KnowledgeUnit, QueryTurn, TurnEvidence
from app.workflows.query import agent_tools, nodes
from app.workflows.query.agent_budget import AgentBudget, AgentBudgetExceeded
from test_query_retrieval import retrieval


@pytest.fixture
def tools(retrieval, monkeypatch):
    sessions, settings, index, add_source, start = retrieval
    primary = add_source()
    lower_rank = add_source()
    denied = add_source(None)
    neighbor = uuid4().hex
    with sessions() as db:
        db.add(Chunk(id=neighbor, revision_id=primary[1], chunk_index=1, title_path=["补充"],
                     content="相邻片段", content_hash=hashlib.sha256("相邻片段".encode()).hexdigest()))
        db.commit()
    settings = settings.model_copy(update={"rerank_top_k": 1})
    requests = []
    monkeypatch.setattr(agent_tools, "create_chat_model", lambda _: SimpleNamespace(invoke=lambda *a, **kw:
        SimpleNamespace(content="假设内容", usage_metadata={"total_tokens": 7})))

    def rerank(query, texts, settings, *, record_usage, before_request):
        assert denied[3] not in texts
        timeout = before_request()
        assert 0 < timeout <= 60
        requests.append(texts)
        record_usage({"total_tokens": 11})
        return [(idx, 0.98 if text == primary[3] else 0.8) for idx, text in enumerate(texts)]

    monkeypatch.setattr(nodes, "rerank_texts", rerank)
    task, attempt, turn = start()
    service = agent_tools.AgentTools(sessions, settings, task, attempt)
    return SimpleNamespace(sessions=sessions, settings=settings, service=service, start=start, turn=turn,
                           primary=primary, other=lower_rank, denied=denied, neighbor=neighbor, requests=requests)


def test_tools_persist_all_provider_inputs_and_limit_context_to_current_search(tools):
    result = tools.service.search_knowledge("合成制度怎么处理？", "q1")
    assert [item["reference"] for item in result["items"]] == [tools.primary[2]]
    assert tools.denied[2] not in str(result) and tools.denied[3] not in str(tools.requests)
    with tools.sessions() as db:
        rows = list(db.scalars(select(TurnEvidence).where(TurnEvidence.turn_id == tools.turn)))
        assert {row.chunk_id for row in rows} == {tools.primary[2], tools.other[2]}
        assert tools.denied[2] in str(db.get(QueryTurn, tools.turn).retrieval_audit)
    assert [call["stage"] for call in tools.service.budget.calls] == ["hyde", "rerank"]
    found = tools.service.read_context(tools.primary[2])
    assert [item["reference"] for item in found["items"]] == [tools.neighbor]
    with pytest.raises(HTTPException) as unreturned:
        tools.service.read_context(tools.other[2])
    assert unreturned.value.status_code == 404
    task, attempt, _ = tools.start()
    another = agent_tools.AgentTools(tools.sessions, tools.settings, task, attempt)
    with pytest.raises(HTTPException) as cross_attempt:
        another.read_context(tools.primary[2])
    assert cross_attempt.value.status_code == 404


def test_revocation_stops_further_tools_and_budget_stops_new_model(tools):
    tools.service.search_knowledge("问题", "q1")
    with tools.sessions() as db:
        db.get(KnowledgeUnit, tools.other[0]).enabled = False  # 发给重排后未向规划模型返回的证据。
        db.commit()
    with pytest.raises(HTTPException) as denied:
        tools.service.read_context(tools.primary[2])
    assert denied.value.status_code == 403 and len(tools.requests) == 1
    task, attempt, _ = tools.start()
    budget = AgentBudget()
    budget.max_model_calls = 0
    another = agent_tools.AgentTools(tools.sessions, tools.settings, task, attempt, budget=budget)
    with pytest.raises(AgentBudgetExceeded):
        another.search_knowledge("问题", "q1")
    assert budget.tools == 1 and budget.calls == [] and len(tools.requests) == 1


def test_query_readiness_requires_models_and_valid_urls(retrieval, monkeypatch):
    _, settings, *_ = retrieval
    monkeypatch.setattr(query_service, "find_spec", lambda name: True)
    ready = settings.model_copy(update={
        "redis_url": SecretStr("redis://localhost:6379/15"), "chat_model": "chat", "rerank_model": "rerank",
        "model_api_key": SecretStr("test-chat"), "rerank_api_key": SecretStr("test-rerank"),
        "model_base_url": "https://chat.example.invalid", "rerank_base_url": "https://rerank.example.invalid",
    })
    assert query_service.query_available(ready)
    assert not query_service.query_available(ready.model_copy(update={"rerank_api_key": SecretStr("")}))
    assert not query_service.query_available(ready.model_copy(update={"model_base_url": "bad-url"}))
