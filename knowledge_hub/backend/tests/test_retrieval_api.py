import hashlib
import json
from time import time
from uuid import uuid4

import fakeredis
import pytest
from pydantic import SecretStr
from sqlalchemy import delete, func, select

from app import retrieval_api, retrieval_service, retrieval_transport
from app.errors import AppError, ExternalServiceError
from app.models import Chunk, Conversation, KnowledgeUnit, QueryTurn, Role, Task, UnitGrant
from test_query_foundation import knowledge


def body(source):
    return {"query": "测试规则", "top_k": 5,
            "scope": [{"unit_id": source[0], "revision_id": source[1]}]}


def index_hit(sessions, source):
    with sessions() as db:
        return {"unit_id": source[0], "revision_id": source[1], "chunk_id": source[2],
                "content_hash": db.get(Chunk, source[2]).content_hash, "score": 0.8}


def fake_search(monkeypatch, sessions, source, score=0.9, after_rerank=None):
    expected = index_hit(sessions, source)

    def hybrid(settings, query, revisions, **kwargs):
        assert revisions == [source[1]]  # 其他全局可读资料不能进入过滤范围
        assert not kwargs.get("probe_revisions")
        return [expected], {}

    def rerank(query, texts, settings, **kwargs):
        assert len(texts) == 1 and "索引伪正文" not in texts[0]
        if after_rerank:
            after_rerank()
        return [(0, score)]

    monkeypatch.setattr(retrieval_service, "hybrid_hits", hybrid)
    monkeypatch.setattr(retrieval_service, "rerank_texts", rerank)
    return expected


def inline_exchange(monkeypatch, sessions, settings, after_worker=None):
    def exchange(_settings, payload):
        result = retrieval_service.retrieve(sessions, settings, payload, lambda: 30)
        assert all("text" not in row and "content" not in row for row in result)
        if after_worker:
            after_worker()
        return {"hits": result}
    monkeypatch.setattr(retrieval_api, "exchange", exchange)


def test_scoped_raw_text_no_conversation_and_empty(setup, login, monkeypatch):
    client, settings, sessions = setup
    source = knowledge(sessions)
    knowledge(sessions)  # 公共资料仍不得自动扩大scope
    hit = fake_search(monkeypatch, sessions, source)
    inline_exchange(monkeypatch, sessions, settings)
    header = login("alice")
    response = client.post("/api/v1/retrieval/search", headers=header, json=body(source))
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "OK" and result["duration_ms"] >= 0
    row = result["hits"][0]
    assert row["unit_id"] == source[0] and row["revision_id"] == source[1]
    assert row["content_sha256"] == hit["content_hash"] == hashlib.sha256(row["text"].encode()).hexdigest()
    assert row["score"] == 0.9 and row["hybrid_score"] == 0.8 and row["rule_version"] is None
    assert row["source_locator"]["chunk_index"] == 0
    fake_search(monkeypatch, sessions, source, score=0.1)
    empty = client.post("/api/v1/retrieval/search", headers=header, json=body(source)).json()
    assert empty["status"] == "EMPTY" and empty["hits"] == []
    with sessions() as db:
        for model in (Conversation, QueryTurn, Task):
            assert db.scalar(select(func.count()).select_from(model)) == 0


@pytest.mark.parametrize("change", ["private", "disabled", "unpublished", "deleted", "stale", "mismatch"])
def test_invalid_scope_never_dispatches(setup, login, monkeypatch, change):
    client, _, sessions = setup
    source = knowledge(sessions, kind=None if change == "private" else "global")
    request = body(source)
    with sessions() as db:
        unit = db.get(KnowledgeUnit, source[0])
        if change == "disabled": unit.enabled = False
        if change == "unpublished": unit.active_revision_id = None
        if change == "deleted": unit.deleted = True
        if change == "stale": request["scope"][0]["revision_id"] = str(uuid4())
        if change == "mismatch": request["scope"][0]["unit_id"] = str(uuid4())
        db.commit()
    monkeypatch.setattr(retrieval_api, "exchange", lambda *_: pytest.fail("invalid scope dispatched"))
    response = client.post("/api/v1/retrieval/search", headers=login("alice"), json=request)
    assert response.status_code == 409 and response.json()["code"] == "SCOPE_INVALID"
    assert "hits" not in response.json()


@pytest.mark.parametrize("phase", ["rerank", "api_exit"])
def test_revoked_during_execution_fails_closed(setup, login, monkeypatch, phase):
    client, settings, sessions = setup
    source = knowledge(sessions)

    def revoke():
        with sessions() as db:
            db.execute(delete(UnitGrant).where(UnitGrant.unit_id == source[0]))
            db.commit()

    fake_search(monkeypatch, sessions, source, after_rerank=revoke if phase == "rerank" else None)
    inline_exchange(monkeypatch, sessions, settings, after_worker=revoke if phase == "api_exit" else None)
    response = client.post("/api/v1/retrieval/search", headers=login("alice"), json=body(source))
    assert response.status_code == 409 and response.json()["code"] == "SCOPE_INVALID"


def test_auth_and_shape(setup, login, monkeypatch):
    client, _, sessions = setup
    source = knowledge(sessions)
    assert client.post("/api/v1/retrieval/search", json=body(source)).status_code == 401
    header = login("alice")
    for update in ({"scope": []}, {"scope": None}, {"top_k": 6}, {"top_k": True}, {"query": "  "},
                   {"scope": body(source)["scope"] * 2}):
        assert client.post("/api/v1/retrieval/search", headers=header,
                           json={**body(source), **update}).status_code == 422
    with sessions() as db:
        db.get(Role, "role-user").permission_codes = []
        db.commit()
    monkeypatch.setattr(retrieval_api, "exchange", lambda *_: pytest.fail("forbidden dispatched"))
    response = client.post("/api/v1/retrieval/search", headers=header, json=body(source))
    assert response.status_code == 403 and response.json()["code"] == "FORBIDDEN"


def test_worker_failure_timeout_and_no_text_cache(setup, monkeypatch):
    _, settings, sessions = setup
    source = knowledge(sessions)
    redis = fakeredis.FakeRedis(decode_responses=True)
    payload = {**body(source), "request_id": str(uuid4()), "user_id": "user-alice", "token_version": 1,
               "deadline": time() + 60}
    live, result = retrieval_transport.keys(payload["request_id"])
    redis.set(live, "1", ex=65)
    fake_search(monkeypatch, sessions, source)
    retrieval_service.execute_retrieval(sessions, settings, redis, payload)
    stored = json.loads(redis.get(result))
    assert len(stored["hits"]) == 1 and "text" not in stored["hits"][0]
    assert 0 < redis.ttl(result) <= 90

    def fail(*args, **kwargs):
        raise ExternalServiceError("must not leak server endpoint")
    monkeypatch.setattr(retrieval_service, "hybrid_hits", fail)
    retrieval_service.execute_retrieval(sessions, settings, redis, payload)
    error = json.loads(redis.get(result))["error"]
    assert error["http_status"] == 503 and error["code"] == "DEPENDENCY_UNAVAILABLE"
    assert "endpoint" not in error["message"]
    redis.delete(result)
    retrieval_service.execute_retrieval(sessions, settings, redis, {**payload, "deadline": time() - 1})
    assert redis.get(result) is None  # 已过期排队任务不执行外部调用


def test_index_out_of_scope_or_corrupt_hash_rejected(setup, monkeypatch):
    _, settings, sessions = setup
    source, other = knowledge(sessions), knowledge(sessions)
    payload = {**body(source), "user_id": "user-alice", "token_version": 1}
    for bad in (index_hit(sessions, other), {**index_hit(sessions, source), "content_hash": "0" * 64}):
        monkeypatch.setattr(retrieval_service, "hybrid_hits", lambda *a, **kw: ([bad], {}))
        with pytest.raises(AppError) as error:
            retrieval_service.retrieve(sessions, settings, payload, lambda: 30)
        assert error.value.code == "DEPENDENCY_UNAVAILABLE"


def test_transport_timeout_cleans_live_marker(setup, monkeypatch):
    _, settings, _ = setup
    redis = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(retrieval_transport.Redis, "from_url", lambda *a, **kw: redis)
    class Sender:
        def send_task(self, name, **kwargs):
            assert name == "knowledge_hub.query.retrieve" and kwargs["queue"] == "hub_query"
        def close(self): pass
    monkeypatch.setattr(retrieval_transport, "create_celery_app", lambda _: Sender())
    monkeypatch.setattr(retrieval_transport, "WAIT_SECONDS", 0.01)
    # Redis EX requires integer even when shortening the HTTP wait in this test.
    original_set = redis.set
    monkeypatch.setattr(redis, "set", lambda k, v, **kw: original_set(k, v, ex=5))
    payload = {"request_id": str(uuid4())}
    with pytest.raises(AppError) as error:
        retrieval_transport.exchange(settings.model_copy(update={"redis_url": SecretStr("redis://localhost:6379/15")}), payload)
    assert error.value.code == "RETRIEVAL_TIMEOUT"
    assert not redis.exists(*retrieval_transport.keys(payload["request_id"]))
