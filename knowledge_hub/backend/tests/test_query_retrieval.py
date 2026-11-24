import json
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.errors import ExternalServiceError
from app.integrations import embedding
from app.integrations.milvus import MilvusStorage
from app.models import Base, Chunk, Conversation, KnowledgeUnit, QueryTurn, Task, UnitGrant
from app.query_service import claim_query, complete_query, save_basis
from app.seed import seed
from app.workflows.query import nodes
from app.workflows.query.graph import QueryGraphRunner
from test_query_foundation import knowledge


@pytest.fixture
def retrieval(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, restricted_cosine_threshold=None,
                        database_url="sqlite+pysqlite:///" + str(tmp_path / "query.sqlite"),
                        jwt_secret="test-only-not-a-live-secret-0123456789")
    engine = create_engine(settings.database_url.get_secret_value(),
                           execution_options={"schema_translate_map": {"hub_v1": None}})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    conversation_id = str(uuid4())
    with sessions() as db:
        seed(db, "Test-only-password-123")
        db.add(Conversation(id=conversation_id, owner_id="user-alice", title="检索验证"))
        db.commit()

    class Index:
        def __init__(self):
            self.rows = {}
            self.requests = []

        def hybrid_search(self, *, collection_name, reqs, ranker, limit, output_fields, timeout=None):
            assert timeout is None or 0 < timeout <= 15
            assert collection_name == settings.milvus_collection
            assert output_fields == ["chunk_id", "unit_id", "revision_id", "content_hash"]
            assert [req.anns_field for req in reqs] == ["dense_vector", "sparse_vector"]
            assert reqs[0].expr == reqs[1].expr and reqs[0].expr.startswith("revision_id in ")
            revision_ids = tuple(json.loads(reqs[0].expr.removeprefix("revision_id in ")))
            assert revision_ids
            self.requests.append((revision_ids, limit))
            return [[self.rows[rev] for rev in revision_ids if rev in self.rows][:limit]]

        def search(self, *, collection_name, data, anns_field, filter, limit, output_fields, search_params, timeout=None):
            assert timeout is None or 0 < timeout <= 15
            assert anns_field == "dense_vector" and search_params == {"metric_type": "COSINE"}
            assert limit == 3 and output_fields == ["chunk_id", "unit_id", "revision_id", "content_hash"]
            revision_ids = tuple(json.loads(filter.removeprefix("revision_id in ")))
            self.requests.append((revision_ids, limit))
            return [[self.rows[rev] for rev in revision_ids if rev in self.rows][:limit]]

        def close(self):
            pass

    index = Index()
    monkeypatch.setattr(MilvusStorage, "from_settings", lambda _: MilvusStorage(index))
    monkeypatch.setattr(embedding, "get_bge_m3_embedding", lambda _: {"dense": [[0.5]], "sparse": [{1: 0.7}]})

    def add_source(kind="global", *, indexed=True):
        unit, rev, chunk_id = knowledge(sessions, kind=kind)
        with sessions() as db:
            chunk = db.get(Chunk, chunk_id)
            if indexed:
                index.rows[rev] = {"entity": {"unit_id": unit, "revision_id": rev, "chunk_id": chunk_id,
                                                "content_hash": chunk.content_hash, "content": "索引正文不能采用"},
                                   "distance": 0.9}
            return unit, rev, chunk_id, chunk.content

    def start(question="如何处理？"):
        task, attempt, turn = (str(uuid4()) for _ in range(3))
        with sessions() as db:
            db.add(Task(id=task, attempt_id=attempt, owner_id="user-alice", owner_token_version=1,
                        kind="query", queue="hub_query", idempotency_key=task))
            db.flush()
            db.add(QueryTurn(id=turn, task_id=task, attempt_id=attempt, conversation_id=conversation_id,
                             question=question))
            db.commit()
        assert claim_query(sessions, task, attempt)
        return task, attempt, turn

    try:
        yield sessions, settings, index, add_source, start
    finally:
        engine.dispose()


def test_parallel_filters_rrf_and_pg_authority(retrieval, monkeypatch):
    sessions, settings, index, add_source, start = retrieval
    allowed = add_source()
    revoked = add_source()
    restricted = add_source(None)
    barrier = Barrier(2)
    encoded = []

    def embed(texts):
        encoded.extend(texts)
        barrier.wait(timeout=5)
        return {"dense": [[0.5]], "sparse": [{1: 0.7}]}

    def hyde(*args, **kwargs):
        with sessions() as db:
            grant = db.scalar(select(UnitGrant).where(UnitGrant.unit_id == revoked[0]))
            db.delete(grant)
            db.commit()
        return "假设文本仅用于召回", {"total_tokens": 11}

    fuse = nodes.FuseRRF.process
    fusions = []

    def count_fusion(self, state):
        fusions.append(1)
        return fuse(self, state)

    def rerank(query, texts, settings, **_kwargs):
        assert query == "如何处理？" and texts == [allowed[3]]
        return [(0, 0.9)]

    monkeypatch.setattr(embedding, "get_bge_m3_embedding", embed)
    monkeypatch.setattr(nodes, "invoke_chat", hyde)
    monkeypatch.setattr(nodes.FuseRRF, "process", count_fusion)
    monkeypatch.setattr(nodes, "rerank_texts", rerank)
    task, attempt, _ = start()
    result = QueryGraphRunner(sessions, settings).run(task, attempt)
    scope = tuple(sorted([allowed[1], revoked[1]]))
    assert index.requests.count((scope, 10)) == 2 and ((restricted[1],), 3) in index.requests
    assert len(fusions) == 1 and len(result["retrieved_chunks"]) == 2
    assert result["retrieved_chunks"][0]["score"] == pytest.approx(2 / 61)
    assert [row["chunk_id"] for row in result["reranked_chunks"]] == [allowed[2]]
    assert {row["chunk_id"] for row in result["retrieval_audit"]["blocked"]} == {restricted[2], revoked[2]}
    assert result["hyde_usage"] == {"total_tokens": 11}
    assert any("假设文本" in text for text in encoded) and "假设文本" not in str(result)


def test_empty_permission_scope_never_runs_unfiltered_search(retrieval, monkeypatch):
    sessions, settings, index, add_source, start = retrieval
    restricted = add_source(None)

    def unexpected(*args, **kwargs):
        pytest.fail("调用了外部模型或不必要的向量化")

    monkeypatch.setattr(nodes, "invoke_chat", unexpected)
    monkeypatch.setattr(nodes, "rerank_texts", unexpected)
    task, attempt, _ = start()
    result = QueryGraphRunner(sessions, settings).run(task, attempt)
    assert index.requests == [((restricted[1],), 3)]
    assert result["restricted_probe"]["state"] == "uncalibrated" and result["reranked_chunks"] == []
    with sessions() as db:
        db.get(KnowledgeUnit, restricted[0]).enabled = False
        db.commit()
    monkeypatch.setattr(embedding, "get_bge_m3_embedding", unexpected)
    result = QueryGraphRunner(sessions, settings).run(task, attempt)
    assert result["restricted_probe"]["state"] == "not_needed" and len(index.requests) == 1


@pytest.mark.parametrize("failure_code", ["QUERY_MODEL_REQUEST", "QUERY_HYDE_RESPONSE"])
def test_hyde_failure_degrades_and_rerank_failure_stays_technical(retrieval, monkeypatch, failure_code):
    sessions, settings, index, add_source, start = retrieval
    chunk = add_source()

    def fail_hyde(*args, **kwargs):
        if failure_code == "QUERY_HYDE_RESPONSE":
            return "", {"total_tokens": 619}
        raise ExternalServiceError(code="QUERY_MODEL_REQUEST")

    def fail_rerank(*args, **kwargs):
        raise ExternalServiceError(code="QUERY_RERANK_REQUEST")

    monkeypatch.setattr(nodes, "invoke_chat", fail_hyde)
    monkeypatch.setattr(nodes, "rerank_texts", lambda *args, **kwargs: [(0, 0.8)])
    task, attempt, _ = start()
    graph = QueryGraphRunner(sessions, settings)
    result = graph.run(task, attempt)
    assert result["warnings"] == [failure_code] and result["retrieval_audit"]["authorized_uncertain"]
    assert result["reranked_chunks"][0]["chunk_id"] == chunk[2]
    monkeypatch.setattr(nodes, "rerank_texts", fail_rerank)
    with pytest.raises(ExternalServiceError, match="外部服务调用失败") as error:
        graph.run(task, attempt)
    assert error.value.code == "QUERY_RERANK_REQUEST"
    index.rows.clear()
    result = graph.run(task, attempt)
    assert result["retrieval_audit"]["authorized_uncertain"] and not result["reranked_chunks"]


def test_history_checked_before_rewrite_and_again_before_recall(retrieval, monkeypatch):
    sessions, settings, index, add_source, start = retrieval
    old = add_source(indexed=False)
    valid = add_source()
    for source, question in ((old, "失效历史提问"), (valid, "当前历史提问")):
        task, attempt, _ = start(question)
        save_basis(sessions, task, attempt, [source[2]])
        complete_query(sessions, task, attempt, answer=question + "的回答", citations=[])
    with sessions() as db:
        db.get(KnowledgeUnit, old[0]).enabled = False
        db.commit()

    def rewrite_then_revoke(settings, messages, **kwargs):
        assert "当前历史提问的回答" in messages[1]["content"]
        assert "失效历史" not in messages[1]["content"]
        with sessions() as db:
            db.get(KnowledgeUnit, valid[0]).enabled = False
            db.commit()
        return "补全后问题", None

    monkeypatch.setattr(nodes, "invoke_chat", rewrite_then_revoke)
    task, attempt, _ = start()
    with pytest.raises(ExternalServiceError) as error:
        QueryGraphRunner(sessions, settings).run(task, attempt)
    assert error.value.code == "QUERY_HISTORY_CHANGED" and index.requests == []


def test_index_hash_mismatch_stops_before_rerank(retrieval, monkeypatch):
    sessions, settings, index, add_source, start = retrieval
    _, revision_id, _, _ = add_source()
    index.rows[revision_id]["entity"]["content_hash"] = "0" * 64
    monkeypatch.setattr(nodes, "invoke_chat", lambda *args, **kwargs: ("假设段落", None))

    def unexpected(*args, **kwargs):
        pytest.fail("不一致的切片发往重排")

    monkeypatch.setattr(nodes, "rerank_texts", unexpected)
    task, attempt, _ = start()
    with pytest.raises(ExternalServiceError) as error:
        QueryGraphRunner(sessions, settings).run(task, attempt)
    assert error.value.code == "QUERY_INDEX_MISMATCH"
