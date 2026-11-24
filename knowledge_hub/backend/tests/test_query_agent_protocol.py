"""QA-A2-01 expert round 1: protocol gates and explicit completion evidence."""
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.config import Settings
from app.errors import ExternalServiceError
from app.workflows.query import agent_flow
from app.workflows.query.agent_budget import AgentBudget, AgentBudgetExceeded
from app.query_agent_execution import execute_agent
from test_agent_execution import configure_model, delivered, finish, route
from test_agent_knowledge_tools import tools
from test_query_retrieval import retrieval
from test_query_foundation import query_runtime


@pytest.mark.parametrize("case,code", [
    ("none", "QUERY_AGENT_NO_ACTION"),
    ("multiple", "QUERY_AGENT_ACTION_COUNT"),
    ("mixed", "QUERY_AGENT_ACTION_COUNT"),
    ("unknown", "QUERY_AGENT_ACTION_UNKNOWN"),
    ("malformed", "QUERY_AGENT_PARSE"),
    ("truncated", "QUERY_AGENT_TRUNCATED"),
    ("filter", "QUERY_AGENT_NO_ACTION"),
])
def test_native_protocol_rejects_invalid_envelopes_without_logging_values(monkeypatch, case, code):
    secret = "PRIVATE_MODEL_TEXT_OR_ARGUMENT"
    request = {"name": "search_knowledge", "args": {"question": secret, "subquestion_id": "q1"}}
    raw = SimpleNamespace(content=secret, usage_metadata={"total_tokens": 5}, invalid_tool_calls=[],
                          response_metadata={"finish_reason": "tool_calls"}, tool_calls=[request])
    if case == "none":
        raw.tool_calls = []
    elif case == "multiple":
        raw.tool_calls *= 2
    elif case == "unknown":
        raw.tool_calls[0]["name"] = secret
    elif case == "malformed":
        raw.tool_calls = []
        raw.invalid_tool_calls = [{"args": secret}]
    elif case == "mixed":
        raw.invalid_tool_calls = [{"args": secret}]
    elif case == "filter":
        raw.tool_calls = []
        raw.response_metadata["finish_reason"] = "content_filter"
    else:
        raw.response_metadata["finish_reason"] = "length"
    invocations = []

    def invoke(*args, **kwargs):
        invocations.append(kwargs)
        return raw

    model = SimpleNamespace(bind_tools=lambda *args, **kwargs: SimpleNamespace(invoke=invoke))
    monkeypatch.setattr(agent_flow, "create_chat_model", lambda _: model)
    service = SimpleNamespace(sessions=nullcontext, check=lambda _: None, phase=lambda _: None,
                              settings=None, budget=AgentBudget())
    with pytest.raises(ExternalServiceError) as failure:
        agent_flow.structured_action(service, agent_flow.Decision, "decision", "synthetic", {},
                                    action_schemas=agent_flow.DECISION_ACTIONS,
                                    max_retries=0 if case in {"none", "malformed"} else 3)
    assert failure.value.code == code
    assert secret not in str(failure.value.details)
    assert failure.value.details["protocol"]["content_length"] == len(secret)
    assert service.budget.decisions == len(invocations) == 1
    assert service.budget.calls[0]["usage"] == raw.usage_metadata
    with pytest.raises(AgentBudgetExceeded):
        agent_flow.structured_action(service, agent_flow.Decision, "decision", "synthetic", {},
                                    action_schemas=agent_flow.DECISION_ACTIONS, max_output=2001)
    assert len(invocations) == 1


def test_route_correction_keeps_forced_schema_and_records_recovered_usage(tools, monkeypatch):
    runtime = tools
    secret = "UNVALIDATED_ROUTE_RESPONSE"
    prompts = []

    def bind(schema, *, method, include_raw):
        assert schema is agent_flow.Route and method == "function_calling" and include_raw

        def invoke(messages, *, timeout, max_tokens):
            assert 0 < timeout <= 60 and max_tokens == 600
            prompts.append(messages)
            if len(prompts) == 1:
                raw = SimpleNamespace(content=secret, response_metadata={"finish_reason": "stop"},
                                      tool_calls=[], usage_metadata={"total_tokens": 5})
                return {"raw": raw, "parsed": None, "parsing_error": None}
            raw = SimpleNamespace(content="", tool_calls=[{"name": "Route"}], usage_metadata={"total_tokens": 7})
            parsed = schema.model_validate(route("clarify", clarification="请补充出差城市。"))
            return {"raw": raw, "parsed": parsed, "parsing_error": None}

        return SimpleNamespace(invoke=invoke)

    monkeypatch.setattr(agent_flow, "create_chat_model", lambda _: SimpleNamespace(with_structured_output=bind))
    settings = runtime.settings.model_copy(update={"agent_structure_max_retries": 3})
    task, attempt, turn = runtime.start("住宿标准是多少？")
    execute_agent(runtime.sessions, settings, task, attempt, AgentBudget(), pytest.fail, lambda _: None)
    data, audit = delivered(runtime, turn)
    initial, corrected = prompts
    assert initial[1] == corrected[1] and "QUERY_AGENT_NO_ACTION" in corrected[0]["content"]
    assert secret not in str(prompts) and secret not in str(audit)
    assert data["clarification"] == "请补充出差城市。" and runtime.requests == []
    assert data["usage"]["stages"]["route"]["total_tokens"] == 12
    assert [call["usage"]["total_tokens"] for call in data["usage"]["calls"]] == [5, 7]
    diagnostic, = audit["agent_diagnostics"]
    assert diagnostic["code"] == "QUERY_AGENT_NO_ACTION" and diagnostic["protocol"]["correction_after_attempt"] == 1


@pytest.mark.parametrize("stop, expected_calls", [("disabled", 1), ("exhausted", 4), ("budget", 1), ("revoked", 1)])
def test_structure_correction_stops_at_config_or_attempt_boundaries(monkeypatch, stop, expected_calls):
    monkeypatch.delenv("HUB_AGENT_STRUCTURE_MAX_RETRIES", raising=False)
    if stop == "disabled":
        monkeypatch.setenv("HUB_AGENT_STRUCTURE_MAX_RETRIES", "0")
    settings = Settings(_env_file=None, database_url="sqlite://", jwt_secret="synthetic-" * 4)
    assert settings.agent_structure_max_retries == (0 if stop == "disabled" else 3)
    budget, prompts, checks = AgentBudget(), [], []
    if stop == "budget":
        for _ in range(budget.max_model_calls - 1):
            budget.start_model("hyde", [], 1)

    def check(_db):
        checks.append(None)
        if stop == "revoked" and prompts:
            raise HTTPException(403)

    def invoke(messages, **_kwargs):
        prompts.append(messages)
        raw = SimpleNamespace(content="UNVALIDATED_TEXT", usage_metadata={"total_tokens": 2})
        return {"raw": raw, "parsed": None, "parsing_error": None}

    service = SimpleNamespace(sessions=nullcontext, check=check, settings=settings, budget=budget,
                              record_diagnostic=lambda *_args, **_kwargs: None)
    model = SimpleNamespace(with_structured_output=lambda *args, **kwargs: SimpleNamespace(invoke=invoke))
    monkeypatch.setattr(agent_flow, "create_chat_model", lambda _: model)
    expected_error = {"budget": AgentBudgetExceeded, "revoked": HTTPException}.get(stop, ExternalServiceError)
    with pytest.raises(expected_error) as failure:
        agent_flow.structured_action(service, agent_flow.Route, "route", "synthetic", {"question": "question"},
                                     max_retries=settings.agent_structure_max_retries)
    if isinstance(failure.value, ExternalServiceError):
        assert failure.value.code == "QUERY_AGENT_NO_ACTION"
    assert len(prompts) == expected_calls
    assert len(checks) == expected_calls + (stop in {"budget", "revoked"})
    assert [row["usage"]["total_tokens"] for row in budget.calls if row["stage"] == "route"] == [2] * expected_calls
    assert all(messages[1] == prompts[0][1] and "UNVALIDATED_TEXT" not in str(messages) for messages in prompts)
    assert all(messages[0]["content"].count("QUERY_AGENT_NO_ACTION") == 1 for messages in prompts[1:])


@pytest.mark.parametrize("invalid", ["unsearched", "unknown_reference"])
def test_finish_cannot_claim_unsearched_or_unobserved_evidence(tools, monkeypatch, invalid):
    runtime = tools

    def plan(schema, payload):
        if schema is agent_flow.Route:
            return route("agent", points=("住宿", "报销"))
        if not payload["steps"]:
            return {"action": "search_knowledge", "subquestion_id": "q1", "question": "住宿"}
        result = finish(payload, "q1")
        item = result["evidence"][0]
        if invalid == "unsearched":
            item["subquestion_id"] = "q2"
        else:
            item["references"] = ["unknown-reference"]
        return result

    configure_model(monkeypatch, plan)
    task, attempt, turn = runtime.start("住宿和报销")
    execute_agent(runtime.sessions, runtime.settings, task, attempt, AgentBudget(), lambda _: None, lambda _: None)
    data, audit = delivered(runtime, turn)
    assert data["coverage"] == "partial" and audit["agent_plan"]["resolved"] == []
    assert audit["agent_diagnostics"][0]["code"] == "QUERY_AGENT_FINISH_EVIDENCE"
    assert len(audit["agent_searches"]) == 1  # No automatic search/claim to make finish succeed.
