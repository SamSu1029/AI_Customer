import json
from contextlib import nullcontext

import httpx
import pytest

from app.config import Settings
from app.integrations.models import invoke_chat
from app.workflows.query import nodes
from app.workflows.query.agent_flow import summarize_agent_usage
from app.workflows.query.agent_tools import AgentTools


@pytest.mark.parametrize("model, expected", [
    ("qwen3.8-flash", False),
    ("qwen3.8-flash-test-snapshot", False),
    ("other-provider-model", None),
])
@pytest.mark.parametrize("path", ["agent", "retrieval_graph"])
def test_hyde_request_disables_supported_thinking_without_changing_answer_mode(monkeypatch, model, expected, path):
    from langchain.chat_models import init_chat_model

    requests = []

    def respond(request):
        assert request.url.host == "model.example.invalid"
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={
            "id": "synthetic", "object": "chat.completion", "created": 0, "model": model,
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "A short synthetic passage."}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 9, "total_tokens": 19},
        })

    settings = Settings(_env_file=None, database_url="sqlite+pysqlite:///:memory:",
                        jwt_secret="test-only-not-a-live-secret-0123456789",
                        chat_model=model, model_api_key="test-key",
                        model_base_url="https://model.example.invalid/v1")
    messages = [{"role": "user", "content": "Synthetic test question"}]
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("langchain.chat_models.init_chat_model",
                            lambda **kwargs: init_chat_model(**kwargs, http_client=client))
        if path == "agent":
            service = AgentTools(nullcontext, settings, "task", "attempt")
            checks = []
            monkeypatch.setattr(service, "check", lambda db: checks.append(True))
            content, usage = service.invoke_hyde(messages)
            assert content == "A short synthetic passage." and usage["total_tokens"] == 19
            assert checks == [True] and len(service.budget.calls) == 1
            saved = summarize_agent_usage(service.budget.calls)
            assert saved["calls"][0]["finish_reason"] == "stop"
            assert saved["calls"][0]["usage"]["total_tokens"] == 19
        else:
            monkeypatch.setattr(nodes, "active_query", lambda *args: (None, None, None))
            monkeypatch.setattr(nodes, "_check_history", lambda *args: None)
            monkeypatch.setattr(nodes, "hybrid_hits", lambda *args, **kwargs: ([], []))
            result = nodes.SearchHyde(nullcontext, settings).process({
                "allowed_revisions": ["source"], "task_id": "task", "attempt_id": "attempt",
                "history": [], "rewritten_query": "Synthetic test question",
            })
            assert result["hyde_warning"] is None and result["hyde_usage"]["total_tokens"] == 19

        # The normal answer caller must retain its existing model configuration.
        invoke_chat(settings, messages, max_tokens=100)

    assert requests[0].get("enable_thinking") is expected
    assert ("enable_thinking" in requests[0]) is (expected is not None)
    assert requests[0].get("max_completion_tokens", requests[0].get("max_tokens")) == 384
    assert "enable_thinking" not in requests[1]
