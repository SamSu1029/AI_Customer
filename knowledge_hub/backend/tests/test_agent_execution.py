import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app import query_service
from app.models import KnowledgeUnit, QueryTurn, User
from app.query_access import recent_history, turn_data
from app.query_agent_execution import execute_agent
from app.workflows.query import agent_flow, agent_tools, answer, nodes
from app.workflows.query.agent_budget import AgentBudget
from test_agent_knowledge_tools import tools
from test_query_retrieval import retrieval
from test_query_foundation import query_runtime
from test_query_streaming import replay, run, start, streaming


def route(mode, query="住宿和报销", points=(), clarification=""):
    return {"route": mode, "query": query, "points": list(points), "clarification": clarification}


def action(kind, question="", point="", resolved=()):
    assert kind == "search_knowledge"
    return {"action": kind, "question": question, "subquestion_id": point}


def finish(payload, *points):
    return {"action": "finish", "evidence": [
        {"subquestion_id": point, "references": payload["references_by_point"][point]}
        for point in points
    ]}


def configure_model(monkeypatch, response, text="根据资料处理[1]。"):
    class Model:
        def bind_tools(self, functions, *, tool_choice, parallel_tool_calls):
            assert tool_choice == "auto" and parallel_tool_calls is False
            assert {item["function"]["name"] for item in functions} == set(agent_flow.DECISION_ACTIONS)

            def invoke(messages, *, timeout, max_tokens):
                assert 0 < timeout <= 60 and max_tokens == 600
                value = response(agent_flow.Decision, json.loads(messages[1]["content"]))
                return SimpleNamespace(usage_metadata={"total_tokens": 3}, content="", invalid_tool_calls=[],
                    response_metadata={"finish_reason": "tool_calls"},
                    tool_calls=[{"name": value["action"], "args": {k: v for k, v in value.items() if k != "action"}}])

            return SimpleNamespace(invoke=invoke)

        def with_structured_output(self, schema, method, include_raw):
            assert method == "function_calling" and include_raw

            def invoke(messages, *, timeout, max_tokens):
                assert 0 < timeout <= 60 and max_tokens == 600
                value = response(schema, json.loads(messages[1]["content"]))
                raw = SimpleNamespace(usage_metadata={"total_tokens": 3})
                try:
                    return {"parsed": schema.model_validate(value), "parsing_error": None, "raw": raw}
                except ValidationError as error:
                    return {"parsed": None, "parsing_error": error, "raw": raw}

            return SimpleNamespace(invoke=invoke)

    monkeypatch.setattr(agent_flow, "create_chat_model", lambda _: Model())
    monkeypatch.setattr(answer, "stream_chat", lambda *args, **kwargs: (item for item in [
        SimpleNamespace(content=text, usage_metadata={"total_tokens": 9}),
    ]))


def delivered(runtime, turn_id):
    with runtime.sessions() as db:
        turn = db.get(QueryTurn, turn_id)
        data = turn_data(db, db.get(User, "user-alice"), turn)
        return data, turn.retrieval_audit


@pytest.mark.parametrize("tool_limit", [1, 4])
def test_agent_uses_previous_search_result_and_preserves_coverage_under_budget(tools, monkeypatch, tool_limit):
    runtime = tools
    with runtime.sessions() as db:
        db.get(KnowledgeUnit, runtime.denied[0]).enabled = False
        db.commit()
    search = nodes.hybrid_hits

    def hybrid(settings, question, revisions, **kwargs):
        hits, probe = search(settings, question, revisions, **kwargs)
        selected = runtime.other[2] if "依据首轮补查报销" in question else runtime.primary[2]
        return [hit for hit in hits if hit["chunk_id"] == selected], probe

    monkeypatch.setattr(nodes, "hybrid_hits", hybrid)
    decisions = []

    def plan(schema, payload):
        if schema is agent_flow.Route:
            return route("agent", points=("住宿", "报销"))
        decisions.append(payload)
        if not payload["steps"]:
            return action("search_knowledge", "首查住宿", "q1")
        if len(payload["steps"]) == 1:
            assert runtime.primary[3] in str(payload["documents"])
            return action("search_knowledge", "依据首轮补查报销", "q2")
        assert runtime.other[3] in str(payload["documents"])
        return finish(payload, "q1", "q2")

    expected_text = "根据资料处理[1][2]。" if tool_limit == 4 else "根据资料处理[1]。"
    configure_model(monkeypatch, plan, expected_text)
    budget = AgentBudget()
    budget.max_tools = tool_limit
    task, attempt, turn = runtime.start("住宿和报销")
    deltas, phases = [], []
    execute_agent(runtime.sessions, runtime.settings, task, attempt, budget, deltas.append, phases.append)
    data, audit = delivered(runtime, turn)
    assert data["status"] == "completed" and data["response_kind"] == "answer"
    assert data["coverage"] == ("complete" if tool_limit == 4 else "partial")
    assert data["result_state"] == ("answered" if tool_limit == 4 else "indeterminate")
    assert data["citations"][0]["chunk_id"] == runtime.primary[2]
    assert len(audit["agent_searches"]) == (2 if tool_limit == 4 else 1)
    assert data["usage"]["total_tokens"] is None and "rerank" in data["usage"]["stages"]
    assert deltas == [expected_text] and phases[0] == "routing" and phases[-1] == "generating"


def test_simple_route_ignores_context_and_term_points(tools, monkeypatch):
    runtime = tools
    original = "Python 3.12.8 安装成功后，Disable path length limit 允许绕过多少字符的路径限制？"
    with runtime.sessions() as db:
        db.get(KnowledgeUnit, runtime.denied[0]).enabled = False
        db.commit()

    def plan(schema, payload):
        assert schema is agent_flow.Route  # A simple question must not enter the decision loop.
        return route("simple", query=original, points=("Python 3.12.8 安装成功后", "Disable path length limit"))

    configure_model(monkeypatch, plan)
    task, attempt, turn = runtime.start(original)
    budget = AgentBudget()
    execute_agent(runtime.sessions, runtime.settings, task, attempt, budget, lambda _: None, lambda _: None)
    data, audit = delivered(runtime, turn)
    assert audit["agent_plan"]["points"] == {"q1": original}
    assert audit["agent_plan"]["resolved"] == ["q1"]
    assert budget.decisions == 0 and len(audit["agent_searches"]) == 1
    assert data["result_state"] == "answered" and data["coverage"] == "complete"
    assert data["open_points"] == [] and data["citations"]


def test_real_multi_question_preserves_unresolved_point_after_partial_answer(tools, monkeypatch):
    runtime = tools
    original = "住宿上限和报销时限各是多少？"
    with runtime.sessions() as db:
        db.get(KnowledgeUnit, runtime.denied[0]).enabled = False
        db.commit()

    def plan(schema, payload):
        if schema is agent_flow.Route:
            return route("agent", query=original, points=("住宿上限", "报销时限"))
        if not payload["steps"]:
            return action("search_knowledge", "住宿上限", "q1")
        return finish(payload, "q1")

    configure_model(monkeypatch, plan)
    task, attempt, turn = runtime.start(original)
    execute_agent(runtime.sessions, runtime.settings, task, attempt, AgentBudget(), lambda _: None, lambda _: None)
    data, audit = delivered(runtime, turn)
    assert audit["agent_plan"]["points"] == {"q1": "住宿上限", "q2": "报销时限"}
    assert audit["agent_plan"]["resolved"] == ["q1"]
    assert data["answer"] and data["citations"]
    assert data["result_state"] == "indeterminate" and data["coverage"] == "partial"
    assert data["open_points"] == [{"text": "报销时限", "reason": "uncertain"}]


def test_clarification_completes_and_is_available_to_next_turn(tools, monkeypatch):
    runtime = tools
    thread = {}

    def plan(schema, payload):
        assert schema is agent_flow.Route
        if "北京" in payload["question"]:
            assert any("哪座城市" in item["answer"] for item in payload["history"])
            return route("simple", query="北京的住宿标准")
        return route("clarify", clarification="您问的是哪座城市？")

    configure_model(monkeypatch, plan)
    task, attempt, turn = runtime.start("住宿标准是多少？")
    execute_agent(runtime.sessions, runtime.settings, task, attempt, AgentBudget(), lambda text: pytest.fail(text),
                  lambda _phase: None)
    data, _ = delivered(runtime, turn)
    assert data["response_kind"] == "clarification" and data["clarification"] == "您问的是哪座城市？"
    assert data["status"] == "completed" and data["result_state"] is data["answer"] is data["coverage"] is None
    with runtime.sessions() as db:
        cid = db.get(QueryTurn, turn).conversation_id
        thread["rows"] = recent_history(db, db.get(User, "user-alice"), cid)
        assert thread["rows"][-1]["answer"] == "您问的是哪座城市？"
    next_task, next_attempt, next_turn = runtime.start("北京")
    execute_agent(runtime.sessions, runtime.settings, next_task, next_attempt, AgentBudget(), lambda _text: None,
                  lambda _phase: None)
    next_data, _ = delivered(runtime, next_turn)
    assert next_data["answer"] == "根据资料处理[1]。" and next_data["response_kind"] == "answer"


@pytest.mark.parametrize("clarify", [True, False])
def test_worker_public_agent_terminal_keeps_clarification_and_refusal_distinct(streaming, monkeypatch, clarify):
    runtime = streaming
    monkeypatch.setattr(query_service, "DEFAULT_QUERY_MODE", "agent_v1")
    monkeypatch.setattr(agent_tools, "create_chat_model", lambda _: SimpleNamespace(invoke=lambda *args, **kwargs:
        SimpleNamespace(content="合成补查材料", usage_metadata={"total_tokens": 4})))

    def selected_model(schema, payload):
        return route("clarify", clarification="请补充出差城市。") if clarify else route("simple", query="问法")

    configure_model(monkeypatch, selected_model, "现有参考资料不足以回答该问题。[1]")
    task = start(runtime)
    run(task)
    snapshot = runtime.client.get(f'/api/v1/tasks/{task["task_id"]}', headers=runtime.header).json()
    history = runtime.client.get(f"/api/v1/conversations/{runtime.cid}", headers=runtime.header).json()["turns"][0]
    terminal = json.loads(replay(runtime, task)[-1].strip().split("data: ", 1)[1])["data"]
    for field in ("status", "response_kind", "result_state", "clarification", "coverage", "open_points"):
        assert snapshot[field] == history[field] == terminal[field]
    assert snapshot["status"] == "completed" and snapshot["result"] == {"answer": None, "citations": [], "images": []}
    assert snapshot["response_kind"] == ("clarification" if clarify else "notice")
    assert snapshot["result_state"] == (None if clarify else "indeterminate")
    assert snapshot["coverage"] == (None if clarify else "none")


def test_length_finish_with_citation_cannot_finish_as_complete(tools, monkeypatch):
    runtime = tools
    configure_model(monkeypatch, lambda schema, payload: route("simple", query="问法"))
    monkeypatch.setattr(answer, "stream_chat", lambda *args, **kwargs: (part for part in [
        SimpleNamespace(content="已核实片段[1]。", usage_metadata=None),
        SimpleNamespace(content="", response_metadata={"finish_reason": "length"},
                        usage_metadata={"total_tokens": 50}),
    ]))
    task, attempt, turn = runtime.start("住宿上限")
    execute_agent(runtime.sessions, runtime.settings, task, attempt, AgentBudget(), lambda _text: None,
                  lambda _phase: None)
    data, audit = delivered(runtime, turn)
    assert data["status"] == "completed" and data["coverage"] == "partial"
    assert data["result_state"] == "indeterminate" and data["citations"]
    assert audit["agent_plan"]["finish_reason"] == "length"


def test_action_specific_searches_finish_with_explicit_point_evidence(tools, monkeypatch):
    runtime = tools
    with runtime.sessions() as db:
        db.get(KnowledgeUnit, runtime.denied[0]).enabled = False
        db.commit()
    second_search_payloads = []

    def plan(schema, payload):
        if schema is agent_flow.Route:
            return route("agent", points=("住宿", "报销"))
        if not payload["steps"]:
            return {"action": "search_knowledge", "question": "住宿标准", "subquestion_id": "q1"}
        assert payload["steps"][0]["points"] == ["q1"]
        if len(payload["steps"]) == 1:
            second_search_payloads.append(payload)
            if len(second_search_payloads) == 1:
                return {"action": "search_knowledge", "question": "无分点的参数"}
            return {"action": "search_knowledge", "question": "根据首轮资料查报销要求", "subquestion_id": "q2"}
        return finish(payload, "q1", "q2")

    configure_model(monkeypatch, plan)
    task, attempt, turn = runtime.start("住宿和报销")
    settings = runtime.settings.model_copy(update={"agent_structure_max_retries": 3})
    execute_agent(runtime.sessions, settings, task, attempt, AgentBudget(), lambda _text: None,
                  lambda _phase: None)
    data, audit = delivered(runtime, turn)
    failed_payload, corrected_payload = second_search_payloads
    assert failed_payload == corrected_payload and len(runtime.requests) == 2
    assert [row["subquestion_id"] for row in audit["agent_searches"]] == ["q1", "q2"]
    assert data["result_state"] == "answered" and data["coverage"] == "complete"
    diagnostic, = audit["agent_diagnostics"]
    assert diagnostic["code"] == "QUERY_AGENT_SCHEMA_MISSING" and diagnostic["fields"] == ["subquestion_id"]
    assert diagnostic["protocol"]["correction_after_attempt"] == 1
    assert not data["open_points"] and "无分点的参数" not in str(audit)


def test_second_decision_invalid_anchor_only_records_safe_diagnostics(tools, monkeypatch):
    runtime = tools
    secret_marker = "不得写入诊断的未知引用"

    def plan(schema, payload):
        if schema is agent_flow.Route:
            return route("agent", points=("住宿", "报销"))
        if not payload["steps"]:
            return {"action": "search_knowledge", "question": "住宿标准", "subquestion_id": "q1"}
        return {"action": "read_context", "anchor_ref": secret_marker}

    configure_model(monkeypatch, plan)
    task, attempt, turn = runtime.start("住宿和报销")
    execute_agent(runtime.sessions, runtime.settings, task, attempt, AgentBudget(), lambda _text: None,
                  lambda _phase: None)
    data, audit = delivered(runtime, turn)
    assert data["result_state"] == "indeterminate" and data["coverage"] == "partial"
    assert audit["agent_diagnostics"] == [{"stage": "tool", "code": "QUERY_AGENT_ANCHOR_UNKNOWN",
                                          "action": "read_context", "fields": [],
                                          "decision_number": 2, "tool_count": 1}]
    assert secret_marker not in str(audit) and "agent_diagnostics" not in data


def test_search_action_without_required_point_is_rejected_before_tool(tools, monkeypatch):
    from app.errors import ExternalServiceError
    runtime = tools
    with runtime.sessions() as db:
        db.get(KnowledgeUnit, runtime.denied[0]).enabled = False
        db.commit()
    first_query = "费用规定是什么？"

    def plan(schema, payload):
        if schema is agent_flow.Route:
            return route("agent", query="交通限额、归档时间和材料要求", points=("交通限额", "归档时间", "材料要求"))
        return {"action": "search_knowledge", "question": first_query}

    configure_model(monkeypatch, plan)
    task, attempt, turn = runtime.start("交通限额、归档时间和材料要求")
    with pytest.raises(ExternalServiceError) as failure:
        execute_agent(runtime.sessions, runtime.settings, task, attempt, AgentBudget(), lambda _text: None,
                      lambda _phase: None)
    assert failure.value.code == "QUERY_AGENT_SCHEMA_MISSING" and runtime.requests == []
    _, audit = delivered(runtime, turn)
    diagnostic = audit["agent_diagnostics"][0]
    assert diagnostic["fields"] == ["subquestion_id"]
    assert diagnostic["protocol"]["action"] == "search_knowledge"
    assert diagnostic["protocol"]["validation_types"] == ["missing"]


def test_search_with_explicit_unregistered_point_does_not_infer(tools, monkeypatch):
    from app.errors import ExternalServiceError

    runtime = tools
    configure_model(monkeypatch, lambda schema, _payload:
                    route("agent", points=("住宿", "报销")) if schema is agent_flow.Route else
                    {"action": "search_knowledge", "subquestion_id": "q3", "question": "查住宿"})
    task, attempt, turn = runtime.start("住宿和报销")
    with pytest.raises(ExternalServiceError) as failure:
        execute_agent(runtime.sessions, runtime.settings, task, attempt, AgentBudget(), lambda _text: None,
                      lambda _phase: None)
    assert failure.value.code == "QUERY_AGENT_POINT_UNKNOWN" and runtime.requests == []
    _, audit = delivered(runtime, turn)
    assert audit["agent_diagnostics"][0]["code"] == "QUERY_AGENT_POINT_UNKNOWN"
