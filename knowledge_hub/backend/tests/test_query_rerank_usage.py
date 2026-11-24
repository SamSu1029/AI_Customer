import sys
from types import ModuleType, SimpleNamespace

import pytest
from pydantic import SecretStr
from requests.exceptions import Timeout

from app.integrations.rerank import rerank_texts
from app.models import QueryTurn
from app.workflows.query import answer, nodes, search
from test_query_foundation import query_runtime
from test_query_streaming import run, start, streaming


@pytest.mark.parametrize("case", ["known", "missing", "request_failed", "not_called"])
def test_persist_rerank_usage_without_claiming_incomplete_total(streaming, monkeypatch, case):
    runtime = streaming
    settings = runtime.client.app.state.settings.model_copy(update={
        "rerank_model": "test-rerank", "rerank_base_url": "https://rerank.example.invalid",
        "rerank_api_key": SecretStr("test-only"),
    })
    runtime.client.app.state.settings = settings
    calls = []

    def call(**kwargs):
        calls.append(kwargs["top_n"])
        if case == "request_failed":
            raise Timeout()
        usage = SimpleNamespace(total_tokens=12) if case == "known" else None
        return SimpleNamespace(status_code=200, usage=usage,
                               output=SimpleNamespace(results=[{"index": 0, "relevance_score": 0.9}]))

    dashscope = ModuleType("dashscope")
    dashscope.TextReRank = SimpleNamespace(call=call)
    errors = ModuleType("dashscope.common.error")
    errors.DashScopeException = type("DashScopeException", (Exception,), {})
    monkeypatch.setitem(sys.modules, "dashscope", dashscope)
    monkeypatch.setitem(sys.modules, "dashscope.common.error", errors)
    monkeypatch.setattr(nodes, "rerank_texts", rerank_texts)
    monkeypatch.setattr(answer, "stream_chat", lambda *_args: (packet for packet in [
        SimpleNamespace(content="授权答案[1]", usage_metadata={"total_tokens": 20}),
    ]))
    if case == "not_called":
        monkeypatch.setattr(nodes, "hybrid_hits", lambda *_args, **_kwargs: ([], search._probe(settings, None, None, ())))

    task = start(runtime)
    run(task)
    with runtime.sessions() as db:
        turn = db.get(QueryTurn, task["turn_id"])
        usage = turn.usage
        assert turn.status == ("failed" if case == "request_failed" else "completed")
        assert usage["stages"]["hyde"] == {"total_tokens": 4}
        if case == "not_called":
            assert not calls and "rerank" not in usage["stages"]
            assert usage["total_tokens"] == 4
        else:
            assert calls == [1]
            assert usage["stages"]["rerank"] == ({"total_tokens": 12} if case == "known" else None)
            assert usage["total_tokens"] is None
        if case in {"known", "missing"}:
            assert usage["stages"]["answer"] == {"total_tokens": 20}
