import asyncio
import hashlib
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import fakeredis
import pytest
from fastapi.security import HTTPAuthorizationCredentials
from redis.exceptions import ConnectionError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app import query_service, query_worker, tasks
from app.integrations.milvus import MilvusStorage
from app.models import AuditEvent, Chunk, KnowledgeUnit, QueryTurn, Task, TurnEvidence, UnitGrant
from app.task_api import event_stream
from app.task_events import TaskEventPublisher, TaskEventReader, stream_key
from app.workflows.query import answer, nodes, search
from test_query_foundation import conversation, finish, knowledge, query_runtime, submit


@pytest.fixture
def streaming(query_runtime, login, monkeypatch):
    client, sessions, sender = query_runtime
    header = login("alice")
    conversation_id = conversation(client, header)
    unit_id, revision_id, chunk_id = knowledge(sessions)
    content = "处置步骤。[图] 【图片描述（自动生成）：状态灯亮起】"
    with sessions() as db:
        row = db.get(Chunk, chunk_id)
        row.content = content
        row.content_hash = digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        db.commit()
    hit = {"unit_id": unit_id, "revision_id": revision_id, "chunk_id": chunk_id, "content_hash": digest, "score": 0.9}
    server = fakeredis.FakeServer()
    store = fakeredis.FakeRedis(server=server, decode_responses=True)
    publisher = TaskEventPublisher(store, max_length=100, ttl_seconds=60)
    monkeypatch.setattr(tasks, "resources", lambda: (sessions, publisher))
    monkeypatch.setattr(query_worker, "get_settings", lambda: client.app.state.settings)
    def hybrid(settings, *_args, **_kwargs):
        return [hit], search._probe(settings, None, None, ())
    monkeypatch.setattr(nodes, "hybrid_hits", hybrid)
    monkeypatch.setattr(nodes, "rerank_texts", lambda *_args, **_kwargs: [(0, 0.9)])
    monkeypatch.setattr(nodes, "invoke_chat", lambda *_args, **_kwargs: ("检索说明", {"total_tokens": 4}))
    try:
        yield SimpleNamespace(client=client, sessions=sessions, sender=sender, header=header,
                              cid=conversation_id, unit=unit_id, chunk=chunk_id, server=server,
                              store=store, publisher=publisher, hit=hit)
    finally:
        store.close()


def start(streaming):
    return submit(streaming.client, streaming.header, streaming.cid)


def run(task):
    tasks.query_execute.run(task["task_id"], task["attempt_id"])


def events(runtime, task):
    key = stream_key(task["task_id"], task["attempt_id"])
    return [(event_id, fields["type"], json.loads(fields["data"])) for event_id, fields in runtime.store.xrange(key)]


def replay(runtime, task, cursor="0-0"):
    class Request:
        app = runtime.client.app

        async def is_disconnected(self):
            return False

    async def read():
        redis = fakeredis.FakeAsyncRedis(server=runtime.server, decode_responses=True)
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=runtime.header["Authorization"][7:])
        try:
            return [message async for message in event_stream(Request(), task["task_id"], task["attempt_id"], cursor,
                                                               credentials, TaskEventReader(redis))]
        finally:
            await redis.aclose()
    return asyncio.run(read())


def test_answer_persists_all_basis_usage_and_citations_before_completion(streaming, monkeypatch):
    runtime = streaming
    prior_evidence = knowledge(runtime.sessions)
    prior = start(runtime)
    finish(runtime.sessions, prior, [prior_evidence[2]])
    task = start(runtime)
    task_url = f'/api/v1/tasks/{task["task_id"]}'
    assert task["answered_at"] is None

    def chat(settings, messages):
        running = runtime.client.get(task_url, headers=runtime.header).json()
        assert running["status"] == "running" and running["answered_at"] is None
        assert running["asked_at"] == task["asked_at"]
        with runtime.sessions() as db:
            turn = db.get(QueryTurn, task["turn_id"])
            evidence = db.scalars(select(TurnEvidence).where(TurnEvidence.turn_id == turn.id)).all()
            assert turn.evidence_ready and {row.chunk_id for row in evidence} == {runtime.chunk, prior_evidence[2]}
        assert "图片描述（自动生成）" in messages[1]["content"]
        assert "不得把图片说明当作原文件正文原句" in messages[0]["content"]
        assert "系统会根据有效引用自动展示关联图片" in messages[0]["content"]
        assert "合成答案[1]" in messages[1]["content"]
        yield SimpleNamespace(content="按处置步骤", usage_metadata=None)
        yield SimpleNamespace(content="核查[1]。", usage_metadata=None)
        yield SimpleNamespace(content="", usage_metadata={"input_tokens": 12, "output_tokens": 7, "total_tokens": 19})

    def publish(task_id, attempt_id, kind, data):
        if kind == "task_completed":
            with runtime.sessions() as db:
                assert db.get(Task, task_id).status == "completed"
                assert db.get(QueryTurn, task["turn_id"]).answer == "按处置步骤核查[1]。"
        return publish_event(task_id, attempt_id, kind, data)

    publish_event = runtime.publisher.publish
    monkeypatch.setattr(answer, "stream_chat", chat)
    monkeypatch.setattr(runtime.publisher, "publish", publish)
    run(task)
    with runtime.sessions() as db:
        turn = db.get(QueryTurn, task["turn_id"])
        asked_at = turn.created_at
        answered_at = db.get(Task, task["task_id"]).updated_at
        assert turn.citations == [{"citation_id": 1, "chunk_id": runtime.chunk}]
        assert turn.usage == {"stages": {"rewrite": {"total_tokens": 4}, "hyde": {"total_tokens": 4},
                                        "answer": {"input_tokens": 12, "output_tokens": 7, "total_tokens": 19}},
                              "total_tokens": 27}
        assert turn.duration_ms >= 0
    published = events(runtime, task)
    assert [kind for _, kind, _ in published] == ["task_started", "answer_delta", "answer_delta", "task_completed"]
    messages = replay(runtime, task, published[1][0])
    assert len(messages) == 2 and "核查[1]" in messages[0] and "event: task_completed" in messages[1]
    assert '"result_state":"answered"' in messages[1]
    terminal = json.loads(messages[1].split("data: ", 1)[1])["data"]
    snapshot = runtime.client.get(task_url, headers=runtime.header).json()
    history = runtime.client.get(f"/api/v1/conversations/{runtime.cid}", headers=runtime.header).json()
    historical_turn = next(turn for turn in history["turns"] if turn["turn_id"] == task["turn_id"])
    runtime.store.delete(stream_key(task["task_id"], task["attempt_id"]))
    fallback = replay(runtime, task)[0]
    assert "event: task_snapshot" in fallback
    fallback_snapshot = json.loads(fallback.split("data: ", 1)[1])
    assert snapshot["asked_at"] == task["asked_at"]
    for field, stored in (("asked_at", asked_at), ("answered_at", answered_at)):
        assert snapshot[field] == terminal[field] == historical_turn[field] == fallback_snapshot[field]
        assert datetime.fromisoformat(snapshot[field]) == stored.replace(tzinfo=stored.tzinfo or timezone.utc)
    citation = runtime.client.get(f'/api/v1/turns/{task["turn_id"]}/sources/{runtime.chunk}', headers=runtime.header)
    assert citation.status_code == 200 and "图片描述（自动生成）" in citation.json()["content"]


@pytest.mark.parametrize("stop", ["revoke", "cancel"])
def test_midstream_revocation_or_cancel_stops_subsequent_text(streaming, monkeypatch, stop):
    runtime = streaming
    task = start(runtime)

    def chat(*_args):
        yield SimpleNamespace(content="已经送出的增量", usage_metadata=None)
        if stop == "revoke":
            with runtime.sessions() as db:
                db.get(KnowledgeUnit, runtime.unit).enabled = False
                db.commit()
        else:
            result = runtime.client.post(f'/api/v1/turns/{task["turn_id"]}/cancel', headers=runtime.header)
            assert result.status_code == 200 and result.json()["status"] == "cancelled"
        yield SimpleNamespace(content="不能送出的增量", usage_metadata=None)

    monkeypatch.setattr(answer, "stream_chat", chat)
    run(task)
    published = events(runtime, task)
    assert [row[2] for row in published if row[1] == "answer_delta"] == [{"delta": "已经送出的增量"}]
    assert published[-1][1] == ("task_cancelled" if stop == "cancel" else "task_failed")
    assert "已经送出的增量" not in str(replay(runtime, task))
    if stop == "cancel":
        snapshot = runtime.client.get(f'/api/v1/tasks/{task["task_id"]}', headers=runtime.header).json()
        assert snapshot["result_state"] is snapshot["notice"] is None
    with runtime.sessions() as db:
        turn, job = db.get(QueryTurn, task["turn_id"]), db.get(Task, task["task_id"])
        assert turn.status == job.status == ("cancelled" if stop == "cancel" else "failed")
        assert turn.answer is None and turn.usage["total_tokens"] is None


@pytest.mark.parametrize("outage", ["notification", "commit"])
def test_persistence_and_notification_fail_independently(streaming, monkeypatch, outage):
    runtime = streaming
    task = start(runtime)

    def chat(*_args):
        yield SimpleNamespace(content="已生成的正文", usage_metadata=None)

    monkeypatch.setattr(answer, "stream_chat", chat)
    publish_event = runtime.publisher.publish
    if outage == "notification":
        def publish(task_id, attempt_id, kind, data):
            if kind == "task_completed":
                raise ConnectionError("isolated notification fault")
            return publish_event(task_id, attempt_id, kind, data)
        monkeypatch.setattr(runtime.publisher, "publish", publish)
    else:
        def fail_commit(*_args, **_kwargs):
            raise SQLAlchemyError("isolated final write fault")
        monkeypatch.setattr(query_service, "complete_query", fail_commit)
    run(task)
    assert all(kind != "task_completed" for _, kind, _ in events(runtime, task))
    runtime.store.delete(stream_key(task["task_id"], task["attempt_id"]))
    [snapshot] = replay(runtime, task)
    assert "event: task_snapshot" in snapshot
    assert ("已生成的正文" in snapshot) == (outage == "notification")
    with runtime.sessions() as db:
        turn = db.get(QueryTurn, task["turn_id"])
        assert turn.status == ("completed" if outage == "notification" else "failed")
        assert turn.usage["stages"]["answer"] is None and turn.usage["total_tokens"] is None


def test_interrupted_redelivery_never_generates_until_explicit_retry(streaming, monkeypatch):
    runtime = streaming
    task = start(runtime)
    model_calls = []

    def chat(*_args):
        model_calls.append(1)
        yield SimpleNamespace(content="局部正文", usage_metadata=None)
        if len(model_calls) == 1:
            raise KeyboardInterrupt

    monkeypatch.setattr(answer, "stream_chat", chat)
    with pytest.raises(KeyboardInterrupt):
        run(task)
    run(task)
    assert len(model_calls) == 1
    with runtime.sessions() as db:
        assert db.get(Task, task["task_id"]).status == db.get(QueryTurn, task["turn_id"]).status == "interrupted"
    assert "局部正文" not in str(replay(runtime, task))
    snapshot = runtime.client.get(f'/api/v1/tasks/{task["task_id"]}', headers=runtime.header).json()
    assert snapshot["result_state"] is snapshot["notice"] is None
    assert snapshot["asked_at"] == task["asked_at"] and snapshot["answered_at"] is None
    url = f'/api/v1/turns/{task["turn_id"]}/retry'
    requested = {"attempt_id": task["attempt_id"]}
    response = runtime.client.post(url, headers=runtime.header, json=requested)
    assert response.status_code == 202
    retry = response.json()
    assert retry["task_id"] == task["task_id"] and retry["turn_id"] == task["turn_id"]
    assert retry["attempt_id"] != task["attempt_id"]
    assert retry["asked_at"] == task["asked_at"] and retry["answered_at"] is None
    assert runtime.client.post(url, headers=runtime.header, json=requested).status_code == 409
    assert runtime.client.get(f'/api/v1/tasks/{task["task_id"]}/events?attempt_id={task["attempt_id"]}',
                              headers=runtime.header).status_code == 409
    with runtime.sessions() as db:
        archive = db.scalar(select(AuditEvent).where(AuditEvent.event_type == "query.attempt_archived"))
        assert archive.details["attempt_id"] == task["attempt_id"] and archive.details["status"] == "interrupted"
        assert archive.details["evidence"][0]["chunk_id"] == runtime.chunk
        assert archive.details["usage"] == {"stages": {"hyde": {"total_tokens": 4}, "answer": None},
                                            "total_tokens": None}
    run(task)  # 晚到的旧尝试不会覆盖重试。
    run(retry)
    assert len(model_calls) == 2 and events(runtime, retry)[-1][1] == "task_completed"


@pytest.mark.parametrize("allowed,threshold,score,scenario,expected", [
    (True, 0.70, 0.20, "below", "answered"),
    (True, 0.70, 0.88, "mixed", "partial_restricted"),
    (False, 0.70, 0.88, "denied", "restricted"),
    (False, 0.70, 0.20, "unrelated", "no_evidence"),
    (True, None, 0.88, "uncalibrated", "indeterminate"),
    (False, 0.70, 0.88, "invalid_hash", "indeterminate"),
    (True, 0.70, 0.88, "rerank_error", "technical_error"),
])
def test_public_outcome_on_history_snapshot_and_sse(streaming, monkeypatch, allowed, threshold, score, scenario, expected):
    runtime = streaming
    settings = runtime.client.app.state.settings.model_copy(update={"restricted_cosine_threshold": threshold})
    runtime.client.app.state.settings = settings
    task = start(runtime)
    unit_id, revision_id, chunk_id = knowledge(runtime.sessions, kind=None)
    with runtime.sessions() as db:
        chunk = db.get(Chunk, chunk_id)
        hidden_content, digest = chunk.content, chunk.content_hash
    if scenario == "invalid_hash":
        digest = "0" * 64
    hidden = {"chunk_id": chunk_id, "unit_id": unit_id, "revision_id": revision_id, "content_hash": digest}
    external = []

    class Index:
        def search(self, *, collection_name, data, anns_field, filter, limit, output_fields, search_params):
            assert anns_field == "dense_vector" and search_params == {"metric_type": "COSINE"}
            assert limit == 3 and json.loads(filter.removeprefix("revision_id in ")) == [revision_id]
            assert set(output_fields) == set(hidden)
            return [[{"entity": hidden, "distance": score}]]

    def hybrid(settings, query, revisions, *, probe_revisions=()):
        if probe_revisions:
            assert query == "合成测试问题"  # 实际问句，HyDE不进行受限探测。
        return ([runtime.hit] if allowed else []), search._probe(settings, MilvusStorage(Index()), [[1.0]], probe_revisions)

    def rerank(query, texts, settings, **_kwargs):
        external.append("rerank")
        assert len(texts) == 1 and hidden_content not in texts[0]
        if scenario == "rerank_error":
            from app.errors import ExternalServiceError
            raise ExternalServiceError(code="QUERY_RERANK_REQUEST")
        return [(0, 0.9)]

    def chat(settings, messages):
        external.append("answer")
        assert hidden_content not in str(messages) and chunk_id not in str(messages)
        yield SimpleNamespace(content="已核实的授权答案[1]", usage_metadata=None)

    monkeypatch.setattr(nodes, "hybrid_hits", hybrid)
    monkeypatch.setattr(nodes, "rerank_texts", rerank)
    monkeypatch.setattr(answer, "stream_chat", chat)
    run(task)
    assert external == (["rerank"] if scenario == "rerank_error" else ["rerank", "answer"] if allowed else [])
    task_url = f'/api/v1/tasks/{task["task_id"]}'
    snapshot = runtime.client.get(task_url, headers=runtime.header).json()
    history = runtime.client.get(f"/api/v1/conversations/{runtime.cid}", headers=runtime.header).json()["turns"][0]
    terminal = json.loads(replay(runtime, task)[-1].strip().split("data: ", 1)[1])["data"]
    assert snapshot["result_state"] == terminal["result_state"] == history["result_state"] == expected
    assert snapshot["notice"] == terminal["notice"] == history["notice"]
    assert all(chunk_id not in str(item) and hidden_content not in str(item) for item in (snapshot, history, terminal))
    assert bool(snapshot["result"]["answer"]) is (allowed and scenario != "rerank_error")
    with runtime.sessions() as db:
        turn = db.get(QueryTurn, task["turn_id"])
        audit = turn.retrieval_audit
        assert audit["result_state"] == expected and audit["notice"] == snapshot["notice"]
        assert audit["restricted_probe"]["score_type"] == "cosine"
        assert audit["restricted_probe"]["threshold"] == threshold
        assert audit["restricted_probe"]["hits"][0]["score"] == score
    if scenario == "mixed":
        # 历史或重放时，已授权的候选不能继续触发受限提示。
        from uuid import uuid4
        with runtime.sessions() as db:
            db.add(UnitGrant(id=str(uuid4()), unit_id=unit_id, kind="global"))
            db.commit()
        snapshot = runtime.client.get(task_url, headers=runtime.header).json()
        assert snapshot["result_state"] == "indeterminate" and snapshot["result"]["answer"]
        assert "权限受限" not in snapshot["notice"]
    if scenario in {"denied", "unrelated", "invalid_hash"}:
        assert all(kind != "answer_delta" for _, kind, _ in events(runtime, task))
