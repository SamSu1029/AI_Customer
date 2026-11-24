from app import query_api, query_service
from app.integrations import embedding
from app.models import Chunk, FaqEntry, PlatformState, QueryTurn
from app.task_events import stream_key
from test_query_foundation import query_runtime, submit
from test_query_streaming import events, replay, run, streaming

QUESTION = "住宿费用标准是什么？"
FAQ_ANSWER = "合成 FAQ 标准答案。"


def publish_faq(runtime):
    with runtime.sessions() as db:
        chunk = db.get(Chunk, runtime.chunk)
        source = {"chunk_id": chunk.id, "revision_id": chunk.revision_id, "unit_id": runtime.unit,
                  "content_hash": chunk.content_hash}
        faq = FaqEntry(id="faq-test", question=QUESTION, answer=FAQ_ANSWER, sources=[source],
                       aliases=[], vector=[1.0, 0.0], frequency=3, confidence=0.9,
                       confidence_basis="合成验证", status="published", enabled=True)
        db.add(faq)
        db.get(PlatformState, 1).faq_epoch += 1
        db.commit()


def test_exact_faq_finishes_inline_and_disabled_faq_cannot_replay(streaming, monkeypatch):
    runtime = streaming
    monkeypatch.setattr(query_service, "FAQ_QUERY_ENABLED", True)
    publish_faq(runtime)
    notifications = []
    monkeypatch.setattr(query_api, "publish_inline_faq", lambda _s, task_id, attempt_id:
                        notifications.append((task_id, attempt_id)))
    task = submit(runtime.client, runtime.header, runtime.cid, question=QUESTION)
    assert task["status"] == "completed" and task["result_state"] == "answered"
    assert task["result"]["answer"] == FAQ_ANSWER and task["result"]["citations"][0]["chunk_id"] == runtime.chunk
    assert not runtime.sender.messages and notifications == [(task["task_id"], task["attempt_id"])]
    assert FAQ_ANSWER in replay(runtime, task)[-1]
    with runtime.sessions() as db:
        turn = db.get(QueryTurn, task["turn_id"])
        assert turn.retrieval_audit["faq_id"] == "faq-test" and turn.retrieval_audit["faq_match"] == "exact"
        db.get(FaqEntry, "faq-test").enabled = False
        db.get(PlatformState, 1).faq_epoch += 1
        db.commit()
    assert FAQ_ANSWER not in replay(runtime, task)[-1]
    another = submit(runtime.client, runtime.header, runtime.cid, question=QUESTION)
    assert another["status"] == "queued" and len(runtime.sender.messages) == 1


def test_semantic_faq_uses_local_vector_before_externals(streaming, monkeypatch):
    runtime = streaming
    monkeypatch.setattr(query_service, "FAQ_QUERY_ENABLED", True)
    publish_faq(runtime)
    question = "我出差住宿的限额是多少？"
    task = submit(runtime.client, runtime.header, runtime.cid, question=question)
    assert task["status"] == "queued"
    vectorized = []

    def encode(questions):
        vectorized.extend(questions)
        return {"dense": [[1.0, 0.0]]}

    def no_external_model(*args):
        raise AssertionError("语义FAQ已命中")

    monkeypatch.setattr(embedding, "get_bge_m3_embedding", encode)
    monkeypatch.setattr(query_service, "query_settings", no_external_model)
    run(task)
    assert vectorized == [question]
    assert [kind for _, kind, _ in events(runtime, task)] == ["task_started", "task_completed"]
    with runtime.sessions() as db:
        turn = db.get(QueryTurn, task["turn_id"])
        assert turn.retrieval_audit["faq_id"] == "faq-test" and turn.retrieval_audit["faq_match"] == "semantic"
        assert turn.answer == FAQ_ANSWER and not turn.usage
    runtime.store.delete(stream_key(task["task_id"], task["attempt_id"]))
    assert FAQ_ANSWER in replay(runtime, task)[-1]
