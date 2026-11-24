"""B3受控执行链；全部HTTP合成，不是实际模型效果证据。"""
import json
import socket
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import create_engine, event


QUESTIONS = {
    "dispute": "当前主要争议是什么？",
    "check": "现有材料能否支持产品存在安全问题？",
    "response": "根据当前证据拟定回应与下一步行动。",
}
PR = {"id": "test-pr", "role": "pr"}
TIME = "2026-11-20T11:05:00+08:00"


@pytest.fixture
def env(tmp_path, monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("REAL_NETWORK_FORBIDDEN")
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(httpx, "post", blocked)
    monkeypatch.setenv("OPINION_RUNTIME", str(tmp_path / "initial-import"))
    # 必须在隔离/网络拦截之后才导入应用；绝不导入test_flow作为辅助。
    from app import db, agent_runner as runner, agent_tools as tools, investigations as service, agent_budget as budget
    engine = create_engine("sqlite:///" + str(tmp_path / "test.db"))
    event.listen(engine, "connect", db.sqlite_setup)
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(db, "RUNTIME", tmp_path)
    db.meta.create_all(engine)
    for key, value in {"OPINION_LLM_KEY": "synthetic-test-key", "OPINION_LLM_BASE_URL": "https://offline.invalid/v1",
                       "OPINION_LLM_MODEL": "synthetic-test-model", "OPINION_ALLOW_PAID": "1"}.items():
        monkeypatch.setenv(key, value)
    fixture_path = Path(__file__).resolve().parents[2] / "fixtures" / "electronics_v1" / "raw.jsonl"
    raw = [json.loads(line) for line in fixture_path.read_text(encoding="utf-8").splitlines()]
    items = [{**row, "event_id": "E1", "canonical_id": "M06" if row["id"] == "M14" else row["id"],
              "dedup_reason": "test_snapshot"} for row in raw]
    # 固定基础产物，仅验证读取一致性，不用合成计数声称真实分析效果。
    stats = {"title": "合成测试事件", "period": {"raw": 14, "unique": 13, "known": 13,
             "negative": 1, "unknown": 0, "negative_rate": 1 / 13, "coverage": 1.0},
             "risk": {"score": 20, "auto_level": "C", "effective_level": "C", "risk_status": "complete"},
             "hours": [], "opinions": [{"id": "G1", "label": "候选反馈", "member_ids": ["M01"],
             "representative_ids": ["M01"]}], "entities": [], "timeline": items,
             "propagation_edges": [{"source": "M06", "target": "M14", "type": "explicit_repost", "evidence_id": "M14"}]}
    with engine.begin() as conn:
        db.put(conn, db.settings, {"id": "1", "model": {"max_calls": 40, "max_input_tokens": 80000, "max_output_tokens": 20000}})
        db.put(conn, db.events, {"id": "E1", "topic_id": "T1", "title": "合成测试事件",
                                "disposition": "tracking", "latest_run_id": "R1"})
        db.put(conn, db.runs, {"id": "R1", "job_id": "old", "topic_id": "T1", "as_of": TIME,
            "start": "2026-11-20T09:00:00+08:00", "end": "2026-11-20T11:00:00+08:00",
            "llm_mode": "mock", "embedding_mode": "fixture", "model": "explicit-fixture",
            "config": {"topic": {"id": "T1"}, "model": {}, "rules": {}, "sources": []},
            "results": {"events": {"E1": stats}, "items": items, "topic": {"period": stats["period"]}, "unassigned_ids": []}})
    def create(scenario="check", mode="live", **changes):
        return service.create_investigation(PR, {"event_id": "E1", "run_id": "R1", "scenario": scenario,
            "question": QUESTIONS[scenario], "agent_mode": mode, "request_key": db.uid("req"), **changes})
    def detail(receipt):return service.get_investigation(PR, receipt["investigation_id"])
    yield SimpleNamespace(db=db, runner=runner, tools=tools, service=service, budget=budget,
                          create=create, detail=detail, patch=monkeypatch)
    engine.dispose()


def tool(name, **args):return {"action": "tool", "name": name, "args": args}


def source_ref(inputs):
    context = inputs["context"]
    for output in context["tools"]:
        if output["tool"] == "read_sources":
            row = output["items"][0]
            return {"source_id": row["id"], "raw_hash": row["raw_hash"], "quote": row["raw_text"]}
    return context["handoffs"][0]["evidence_refs"][0]


def candidate(inputs):
    ref = source_ref(inputs)
    kinds = {"dispute": ["focus"], "check": ["assessment"], "response": ["response", "action"]}[inputs["scenario"]]
    text = "资料记录了一项反馈，原因仍待核实。" + ("修订后保留归因。" if inputs["phase"] == "revise" else "")
    packets = inputs["context"]["handoffs"]
    return {"scenario": inputs["scenario"], "answer_sections": [
        {"kind": kind, "nature": "assessment" if kind != "action" else "suggestion", "text": text, "evidence_refs": [ref]}
        for kind in kinds], "evidence_refs": [ref], "unknowns": ["原因待核实"], "limitations": [],
        "used_handoff_ids": [p["handoff_id"] for p in packets],
        "used_finding_ids": [f["finding_id"] for p in packets for f in p["findings"]]}


def provider(*, revise=False, extra_review_read=False):
    """由合成响应选择路径；测试执行的仍是正式HTTP预算/解析和运行器。"""
    read_candidates = set()
    reviewed = set()
    def decide(inputs):
        role, phase = inputs["role"], inputs["phase"]
        outputs = inputs["context"]["tools"]
        names = [o["tool"] for o in outputs]
        if phase == "review":
            envelope = inputs["context"]["candidate"]
            cid = envelope["candidate_id"]
            if extra_review_read and cid not in read_candidates:
                read_candidates.add(cid)
                return tool("read_sources", source_ids=["M01"])
            packet = inputs["context"]["handoffs"][-1]
            verdict = "revise" if revise and not reviewed else "pass"
            reviewed.add(cid)
            return {"action": "review", "candidate_id": cid, "candidate_hash": envelope["candidate_hash"],
                    "verdict": verdict, "issues": ["请补归因"] if verdict == "revise" else [],
                    "used_handoff_ids": [packet["handoff_id"]],
                    "used_finding_ids": [f["finding_id"] for f in packet["findings"]]}
        if role == "analyst" and "read_analysis" not in names:return tool("read_analysis", kind="opinions")
        if role != "responder" and "read_sources" not in names:return tool("read_sources", source_ids=["M01"])
        if role == "verifier" and inputs["scenario"] == "response":
            ref = source_ref(inputs)
            return {"action": "handoff", "to": "responder", "packet": {
                "handoff_id": "HM-test", "from": "verifier", "to": "responder", "snapshot_hash": inputs["snapshot_hash"],
                "task": "据材料拟定建议", "findings": [{"finding_id": "FM-test", "text": "用户反馈存在，原因未知。",
                "nature": "source_statement", "support": "insufficient", "evidence_refs": [ref]}],
                "evidence_refs": [ref], "unknowns": ["原因待核实"], "limitations": []}}
        if role == "responder" and "read_actions" not in names:return tool("read_actions")
        return {"action": "finish", "candidate": candidate(inputs)}
    return decide


def fake_http(env, receipt, decide, *, usage=None):
    calls = []
    def post(url, **kwargs):
        assert url == "https://offline.invalid/v1/chat/completions"
        assert "json" not in kwargs and isinstance(kwargs["content"], bytes)
        body = json.loads(kwargs["content"])
        inputs = json.loads(body["messages"][1]["content"])
        # 用独立连接读取；证明预留在发送前已提交，且字节数完全一致。
        inv = env.detail(receipt)
        entry = inv["budget"]["requests"][-1]
        assert entry["status"] == "reserved"
        assert entry["reserved"]["input_tokens"] == len(kwargs["content"]) + env.budget.INPUT_MARGIN
        assert entry["reserved"]["output_tokens"] == body["max_tokens"]
        assert entry["model"] == body["model"]
        calls.append(deepcopy(inputs))
        result = decide(inputs)
        if isinstance(result, httpx.Response):return result
        text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        return httpx.Response(200, json={"usage": usage if usage is not None else {"prompt_tokens": 100, "completion_tokens": 50},
            "choices": [{"message": {"content": text}}]})
    env.patch.setattr(httpx, "post", post)
    return calls


def test_three_mock_scenarios_and_strict_input(env):
    paths = []
    for scenario in QUESTIONS:
        receipt = env.create(scenario, "mock")
        assert env.runner.execute_investigation(receipt["job_id"])["status"] == "succeeded"
        inv = env.detail(receipt)
        assert inv["availability"] == "limited" and inv["result"]["scenario"] == scenario
        assert inv["budget"]["requests"] == []
        paths.append([s["details"]["name"] for s in inv["steps"] if s["kind"] == "tool"])
        if scenario != "check":assert any(s["kind"] == "review" for s in inv["steps"]) and inv["handoffs"]
        assert env.runner.execute_investigation(receipt["job_id"]) is None  # 未领取不执行
    assert paths[0] != paths[1] != paths[2]
    wrong = env.create(mode="mock", question="任意新问题")
    env.runner.execute_investigation(wrong["job_id"])
    assert env.detail(wrong)["stop_reason"]["code"] == "MOCK_NOT_SUPPORTED"
    with env.db.engine.begin() as conn:
        run = env.db.get(conn, env.db.runs, "R1")
        run["results"]["items"][0]["raw_text"] += "新增信息"
        env.db.put(conn, env.db.runs, run)
    wrong = env.create(mode="mock")
    env.runner.execute_investigation(wrong["job_id"])
    assert env.detail(wrong)["status"] == "failed"


def test_response_handoff_isolation_and_one_revision(env):
    receipt = env.create("response")
    normal = provider(revise=True)
    def long_review(inputs):
        action = normal(inputs)
        if action.get("verdict") == "revise":action["issues"] = ["请补充来源归因。" * 50] * 20
        return action
    calls = fake_http(env, receipt, long_review)
    assert env.runner.execute_investigation(receipt["job_id"])["status"] == "succeeded"
    inv = env.detail(receipt)
    assert inv["budget"]["counts"]["revisions"] == 1
    candidates = inv["attempts"][0]["candidates"]
    assert len(candidates) == 2 and candidates[0]["candidate_hash"] != candidates[1]["candidate_hash"]
    reviews = [s["details"] for s in inv["steps"] if s["kind"] == "review"]
    assert [r["verdict"] for r in reviews] == ["revise", "pass"]
    assert reviews[-1]["candidate_hash"] == inv["result_hash"]
    assert reviews[0]["issues_truncated"] and len(reviews[0]["issues"]) == 5
    preloads = [s for s in inv["steps"] if s["kind"] == "review_sources"]
    assert [s["details"]["candidate_id"] for s in preloads] == [c["candidate_id"] for c in candidates]
    assert [s["details"]["candidate_hash"] for s in preloads] == [c["candidate_hash"] for c in candidates]
    for call in (c for c in calls if c["phase"] == "review"):
        context = call["context"]
        assert context["review_preload"]["complete"]
        assert context["review_preload"]["candidate_hash"] == context["candidate"]["candidate_hash"]
        loaded = [r for r in context["tools"] if r.get("initiator") == "system_review_prerequisite"]
        assert len(loaded) == 1 and loaded[0]["candidate_id"] == context["candidate"]["candidate_id"]
        assert loaded[0]["items"][0]["raw_text"] == context["candidate"]["candidate"]["evidence_refs"][0]["quote"]
    assert all(len(json.dumps(s["details"], ensure_ascii=False).encode()) < 16384 for s in inv["steps"])
    first_responder = next(c for c in calls if c["role"] == "responder")
    assert first_responder["context"]["tools"] == []
    assert all(not any(r.get("initiator") == "system_review_prerequisite" for r in c["context"]["tools"])
               for c in calls if c["role"] == "responder")
    assert first_responder["context"]["handoffs"][0]["findings"][0]["finding_id"] == "FM-test"
    assert "FM-test" in inv["result"]["used_finding_ids"]
    saved = json.dumps(inv["steps"], ensure_ascii=False)
    assert "raw_text" not in saved and "synthetic-test-key" not in saved and "messages" not in saved
    assert all(r["status"] == "settled" for r in inv["budget"]["requests"])


@pytest.mark.parametrize("verdict", ["pass", "reject"])
def test_b9_review_uses_system_loaded_sources_and_remains_independent(env, verdict):
    fixture = json.loads((Path(__file__).parent / "fixtures" / "b9_review_without_reread.json").read_text(encoding="utf-8"))
    actions = iter(json.loads(row["public_action_content"]) for row in fixture["actions"])
    normal = provider()
    receipt = env.create("response")
    def decide(inputs):
        action = next(actions)
        if action["action"] == "handoff":
            action["packet"]["snapshot_hash"] = inputs["snapshot_hash"]
        if action["action"] == "review":
            binding = normal(inputs)
            assert binding["action"] == "review"
            for key in ("candidate_id", "candidate_hash", "used_handoff_ids", "used_finding_ids"):
                action[key] = binding[key]
            action.update(verdict=verdict, issues=["拒绝当前候选"] if verdict == "reject" else [])
            context = inputs["context"]
            assert context["review_preload"]["complete"]
            assert context["review_preload"]["candidate_id"] == action["candidate_id"]
            loaded = [r for r in context["tools"] if r.get("initiator") == "system_review_prerequisite"]
            assert len(loaded) == 1
            assert {r["id"] for r in loaded[0]["items"]} == {"M01", "M05"}
            assert all(r["raw_text"] and r["raw_hash"] for r in loaded[0]["items"])
        return action
    calls = fake_http(env, receipt, decide)
    env.runner.execute_investigation(receipt["job_id"])
    inv = env.detail(receipt)
    assert len(calls) == 5
    assert [c["role"] for c in calls] == ["verifier", "verifier", "verifier", "responder", "verifier"]
    assert inv["budget"]["counts"]["tools"] == 2  # 模型查询一次 + 系统复核前置一次
    assert sum(s["kind"] == "correction" for s in inv["steps"]) == 1  # 首次编造hash仍被拒绝
    preloaded = next(s for s in inv["steps"] if s["kind"] == "review_sources")
    review = next(s for s in inv["steps"] if s["kind"] == "review")
    assert preloaded["sequence"] < review["sequence"] and "非模型选择" in preloaded["summary"]
    assert preloaded["details"]["candidate_hash"] == review["details"]["candidate_hash"]
    assert inv["status"] == ("succeeded" if verdict == "pass" else "failed")
    if verdict == "reject":
        assert inv["stop_reason"]["code"] == "REVIEW_REJECTED" and inv["result"] is None
    else:
        assert inv["result_hash"] == review["details"]["candidate_hash"]


@pytest.mark.parametrize("failure", ["read_error", "missing", "truncated"])
def test_review_preload_failure_stops_before_model_call(env, failure):
    receipt = env.create("response")
    original = env.runner.execute_tool
    def broken(snapshot, role, name, args):
        is_preload = bool(env.detail(receipt)["attempts"][-1]["candidates"]) and name == "read_sources"
        if is_preload and failure == "read_error":
            raise env.budget.InvestigationError("INVALID_REF", "PRIVATE_SOURCE_READ_FAILURE")
        result = original(snapshot, role, name, args)
        if is_preload:
            if failure == "missing":result["items"] = []
            if failure == "truncated":result["truncated"] = True
        return result
    env.patch.setattr(env.runner, "execute_tool", broken)
    calls = fake_http(env, receipt, provider())
    env.runner.execute_investigation(receipt["job_id"])
    inv = env.detail(receipt)
    assert inv["status"] == "failed" and inv["result"] is None
    assert len(calls) == 4 and all(c["phase"] != "review" for c in calls)
    assert inv["budget"]["counts"]["tools"] == 3
    assert inv["stop_reason"]["code"] == ("REVIEW_SOURCE_READ_FAILED" if failure == "read_error" else "REVIEW_SOURCES_INCOMPLETE")
    assert not any(s["kind"] in ("correction", "review") for s in inv["steps"])
    failed = next(s for s in inv["steps"] if s["kind"] == "review_sources_failed")
    assert failed["details"]["candidate_id"] == inv["attempts"][0]["candidates"][0]["candidate_id"]
    assert "PRIVATE_SOURCE_READ_FAILURE" not in json.dumps(inv)


@pytest.mark.parametrize("tool_limit", [4, 3])
def test_review_preload_batches_and_partial_budget_stop(env, tool_limit):
    receipt = env.create("dispute")
    ids = [row["id"] for row in env.detail(receipt)["snapshot"]["evidence"][:6]]
    with env.db.engine.begin() as conn:
        inv = env.db.get(conn, env.db.investigations, receipt["investigation_id"])
        inv["budget"]["limits"]["tools"] = tool_limit
        env.db.put(conn, env.db.investigations, inv)
    normal = provider()
    def decide(inputs):
        if inputs["phase"] == "review":return normal(inputs)
        reads = [r for r in inputs["context"]["tools"] if r["tool"] == "read_sources"]
        if len(reads) < 2:return tool("read_sources", source_ids=ids[:5] if not reads else ids[5:])
        data = candidate(inputs)
        refs = [{"source_id": row["id"], "raw_hash": row["raw_hash"], "quote": row["raw_text"]}
                for result in reads for row in result["items"]]
        data["evidence_refs"] = refs
        data["answer_sections"][0]["evidence_refs"] = refs  # 汇总与段落重复引用需去重分批
        return {"action": "finish", "candidate": data}
    calls = fake_http(env, receipt, decide)
    env.runner.execute_investigation(receipt["job_id"])
    inv = env.detail(receipt)
    preloads = [s for s in inv["steps"] if s["kind"] == "review_sources"]
    assert [len(s["details"]["args"]["source_ids"]) for s in preloads] == ([5, 1] if tool_limit == 4 else [5])
    assert inv["budget"]["counts"]["tools"] == tool_limit
    if tool_limit == 4:
        assert inv["status"] == "succeeded" and len(calls) == 4
        assert set(calls[-1]["context"]["review_preload"]["source_ids"]) == set(ids)
    else:
        assert inv["status"] == "failed" and inv["stop_reason"]["code"] == "STEP_LIMIT"
        assert len(calls) == 3 and all(c["phase"] != "review" for c in calls)
        assert inv["result"] is None and not any(s["kind"] == "correction" for s in inv["steps"])
        assert any(s["kind"] == "review_sources_failed" for s in inv["steps"])


def test_b6_rejected_finishes_have_safe_actionable_correction(env):
    fixture = json.loads((Path(__file__).parent / "fixtures" / "b6_rejected_finish.json").read_text(encoding="utf-8"))
    rejected = [row["public_action_content"] for row in fixture["actions"]]
    source_ids = [ref["source_id"] for ref in json.loads(rejected[0])["candidate"]["evidence_refs"]]
    actions = iter([tool("read_sources", source_ids=source_ids), rejected[0],
                    tool("read_sources", source_ids=source_ids), rejected[1]])
    receipt = env.create("response")
    calls = fake_http(env, receipt, lambda inputs: next(actions))
    env.runner.execute_investigation(receipt["job_id"])
    inv = env.detail(receipt)
    assert inv["status"] == "failed" and inv["stop_reason"]["code"] == "MODEL_INVALID"
    assert len(calls) == 4 and len(inv["attempts"]) == 1
    assert inv["result"] is None and not inv["handoffs"] and not inv["attempts"][0]["candidates"]
    corrections = [s["details"] for s in inv["steps"] if s["kind"] == "correction"]
    assert len(corrections) == 1
    feedback = corrections[0]
    assert calls[2]["context"]["correction"] == feedback
    assert (feedback["scenario"], feedback["role"], feedback["phase"]) == ("response", "verifier", "investigate")
    assert set(feedback["legal_actions"]) == {"tool", "stop", "handoff"}
    assert feedback["handoff_to"] == "responder"
    assert feedback["missing_required_sections"] == ["action"]
    assert feedback["field"] == "candidate.answer_sections" and feedback["error_type"] == "schema_validation_failed"
    saved = json.dumps(feedback, ensure_ascii=False)
    assert all(ref["quote"] not in saved for ref in json.loads(rejected[0])["candidate"]["evidence_refs"])
    assert "synthetic-test-key" not in saved and "raw_text" not in saved and "messages" not in saved
    assert all(entry["status"] == "settled" for entry in inv["budget"]["requests"])


@pytest.mark.parametrize("fault", ["cross_ref", "forbidden_tool", "review_binding", "unread_review", "invented_usage"])
def test_invalid_decisions_never_publish_intermediate(env, fault):
    receipt = env.create("response" if fault == "forbidden_tool" else "dispute")
    normal = provider()
    if fault == "unread_review":
        # 故意移除系统前置条件，原review回读守卫仍必须拒绝；不等于真实读取失败路径。
        env.patch.setattr(env.runner._Run, "preload_review_sources", lambda self: None)
    def decide(inputs):
        if fault == "forbidden_tool" and inputs["role"] == "responder":return tool("read_analysis", kind="opinions")
        action = normal(inputs)
        if action["action"] == "finish":
            if fault == "cross_ref":action["candidate"]["answer_sections"][0]["evidence_refs"][0]["source_id"] = "OTHER_EVENT"
            if fault == "invented_usage":action["candidate"]["used_handoff_ids"] = ["NEVER_DELIVERED"]
        if fault == "review_binding" and action["action"] == "review":action["candidate_hash"] = "0" * 64
        return action
    fake_http(env, receipt, decide)
    env.runner.execute_investigation(receipt["job_id"])
    inv = env.detail(receipt)
    assert inv["status"] == "failed" and inv["availability"] == "unavailable" and inv["result"] is None
    assert inv["stop_reason"]["code"] in ("INVALID_REF", "FORBIDDEN")
    assert sum(s["kind"] == "correction" for s in inv["steps"]) == 1


def test_usage_settled_before_invalid_json_then_repair(env):
    receipt = env.create()
    normal = provider()
    count = 0
    def decide(inputs):
        nonlocal count
        count += 1
        if count == 1:return "{bad-json"
        inv = env.detail(receipt)
        assert inv["budget"]["requests"][0]["status"] == "settled"
        assert inv["budget"]["requests"][0]["usage"]["input_tokens"] == 123
        return normal(inputs)
    fake_http(env, receipt, decide, usage={"prompt_tokens": 123, "completion_tokens": 22})
    env.runner.execute_investigation(receipt["job_id"])
    inv = env.detail(receipt)
    assert inv["status"] == "succeeded" and len(inv["budget"]["requests"]) == 3


@pytest.mark.parametrize("failure", ["timeout", "http", "overage", "missing_usage"])
def test_transport_and_usage_boundaries(env, failure):
    receipt = env.create()
    normal = provider()
    def decide(inputs):
        if failure == "timeout":raise httpx.ReadTimeout("PRIVATE_REMOTE_TEXT")
        if failure == "http":return httpx.Response(503, text="PRIVATE_REMOTE_TEXT")
        return normal(inputs)
    usage = {"prompt_tokens": 999999, "completion_tokens": 1} if failure == "overage" else ({} if failure == "missing_usage" else None)
    calls = fake_http(env, receipt, decide, usage=usage)
    env.runner.execute_investigation(receipt["job_id"])
    inv = env.detail(receipt)
    if failure == "missing_usage":
        # 缺usage仍可使用合法内容，但保留保守预留/未知用量，不返还。
        assert inv["status"] == "succeeded"
        assert not inv["budget_progress"]["usage_known"]
    else:
        assert inv["status"] == "failed" and inv["result"] is None and len(calls) == 1
    record = inv["budget"]["requests"][0]
    assert record["status"] == ("settled" if failure == "overage" else "unknown")
    assert "PRIVATE_REMOTE_TEXT" not in json.dumps(inv)


@pytest.mark.parametrize("case", ["recover", "repeat_again", "correction_already_used"])
def test_repeated_tool_uses_single_correction(env, case):
    receipt = env.create()
    normal = provider()
    count = 0
    def decide(inputs):
        nonlocal count
        count += 1
        if case == "correction_already_used" and count == 1:return "{bad-json"
        if case == "recover" and count == 3:return normal(inputs)
        return tool("read_sources", source_ids=["M01"])
    calls = fake_http(env, receipt, decide)
    env.runner.execute_investigation(receipt["job_id"])
    inv = env.detail(receipt)
    assert len(calls) == 3 and len(inv["attempts"]) == 1
    assert inv["budget"]["counts"]["tools"] == 1
    assert sum(step["kind"] == "tool" for step in inv["steps"]) == 1
    corrections = [step["details"] for step in inv["steps"] if step["kind"] == "correction"]
    assert len(corrections) == 1
    expected = "MODEL_INVALID" if case == "correction_already_used" else "REPEATED_ACTION"
    assert corrections[0]["code"] == expected
    assert calls[2]["context"]["correction"] == corrections[0]
    assert len(calls[2]["context"]["tools"]) == 1
    if case != "correction_already_used":assert "context.tools" in corrections[0]["instruction"]
    if case == "recover":
        assert inv["status"] == "succeeded" and inv["result"]
    else:
        assert inv["status"] == "failed" and inv["result"] is None
        assert inv["stop_reason"]["code"] == "REPEATED_ACTION"
    assert all(entry["status"] == "settled" for entry in inv["budget"]["requests"])


def test_repetition_step_and_request_budgets(env):
    repeated = env.create()
    calls = fake_http(env, repeated, lambda inputs: tool("read_sources", source_ids=["M01"]))
    env.runner.execute_investigation(repeated["job_id"])
    assert env.detail(repeated)["stop_reason"]["code"] == "REPEATED_ACTION" and len(calls) == 3
    for counter in ("decisions", "requests"):
        receipt = env.create()
        # 受控小额度，验证运行器接入B2限额；不重复B2账本自身用例。
        with env.db.engine.begin() as conn:
            inv = env.db.get(conn, env.db.investigations, receipt["investigation_id"])
            inv["budget"]["limits"][counter] = 1
            env.db.put(conn, env.db.investigations, inv)
        calls = fake_http(env, receipt, provider())
        env.runner.execute_investigation(receipt["job_id"])
        inv = env.detail(receipt)
        assert inv["status"] == "failed" and len(calls) == 1 and inv["result"] is None
        assert inv["stop_reason"]["code"] == ("STEP_LIMIT" if counter == "decisions" else "BUDGET_EXCEEDED")


def test_recovery_retry_and_late_failure_do_not_overwrite(env):
    receipt = env.create()
    def crash(inputs):
        env.service.recover_running()
        return tool("read_sources", source_ids=["M01"])
    fake_http(env, receipt, crash)
    assert env.runner.execute_investigation(receipt["job_id"]) is None
    inv = env.detail(receipt)
    assert inv["stop_reason"]["code"] == "WORKER_RESTARTED"
    assert inv["budget"]["requests"][0]["status"] == "unknown"
    env.service.retry_failed(PR, receipt["job_id"])
    fake_http(env, receipt, provider())
    original = env.service.complete
    def after_commit(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("late synthetic error")
    env.patch.setattr(env.service, "complete", after_commit)
    assert env.runner.execute_investigation(receipt["job_id"]) is None
    inv = env.detail(receipt)
    assert inv["status"] == "succeeded" and inv["result"]
    assert len(inv["attempts"]) == 2 and len(inv["budget"]["requests"]) == 3
    assert inv["budget"]["counts"]["decisions"] == 3


def test_tools_are_snapshot_only_and_copy_values(env):
    receipt = env.create(mode="mock")
    snapshot = env.detail(receipt)["snapshot"]
    original = deepcopy(snapshot)
    metrics = env.tools.execute_tool(snapshot, "analyst", "read_metrics", {"scope": "period"})
    assert next(r["value"] for r in metrics["items"] if r["metric_ref"] == "period.negative_rate") == snapshot["statistics"]["period"]["negative_rate"]
    metrics["items"][0]["value"] = -999
    duplicates = env.tools.execute_tool(snapshot, "verifier", "read_duplicates", {"source_id": "M14"})
    assert duplicates["canonical_id"] == "M06" and {r["id"] for r in duplicates["items"]} == {"M06", "M14"}
    found = env.tools.execute_tool(snapshot, "analyst", "find_evidence", {"keywords": ["澄星"], "page_size": 1})
    assert found["truncated"] and found["total"] == 14 and len(found["items"]) == 1
    assert snapshot == original
    lengthy = deepcopy(snapshot)
    lengthy["actions"] = [{"id": "ACT1", "reason": "长" * 5000}]
    actions = env.tools.execute_tool(lengthy, "responder", "read_actions", {})
    assert actions["truncated"] and actions["truncation_note"]
    assert len(actions["items"][0]["reason"]) == 2000
    assert len(lengthy["actions"][0]["reason"]) == 5000


def test_source_projection_ids_across_tools_and_reference_validation(env):
    receipt = env.create(mode="mock")
    run = env.runner._Run(env.service.claim(receipt["job_id"]))
    snapshot = run.snapshot
    original = deepcopy(snapshot)
    anchor = snapshot["evidence"][0]
    requests = [
        ("read_sources", {"source_ids": [anchor["id"]]}),
        ("find_evidence", {"keywords": [anchor["raw_text"][:2]], "page_size": 10}),
        ("read_duplicates", {"source_id": anchor["id"]}),
        ("read_analysis", {"kind": "timeline"}),
    ]
    for name, args in requests:
        output = env.tools.execute_tool(snapshot, "verifier", name, args)
        assert output["items"]
        run.exposed["verifier"].update(row["id"] for row in output["items"])
        for row in output["items"]:
            source = run.sources[row["id"]]
            assert row["source_id"] == row["id"] == source["id"]
            assert row["channel_id"] == source["source_id"]
            ref = {"source_id": row["source_id"], "raw_hash": row["raw_hash"],
                   "quote": row.get("quote", row.get("raw_text", source["raw_text"]))}
            run.validate_refs({"evidence_refs": [ref]}, "verifier")
            with pytest.raises(env.runner.InvalidDecision) as rejected:
                run.validate_refs({"evidence_refs": [{**ref, "source_id": row["channel_id"]}]}, "verifier")
            assert rejected.value.code == "INVALID_REF"
        output["items"][0]["channel_id"] = "changed-output-only"
    assert snapshot == original


def test_response_author_provenance_isolated_rebound_and_wrong_ids_rejected(env):
    receipt = env.create("response")
    original_review = env.runner._Run.review
    seen = []
    def inspect_review(run, action):
        provenance = run.context["verifier"]["author_usage_provenance"]
        candidate_data = run.envelope.candidate.model_dump(mode="json")
        assert provenance["candidate_id"] == run.envelope.candidate_id
        assert provenance["candidate_hash"] == run.envelope.candidate_hash
        assert provenance["author"] == "responder"
        assert provenance["used_handoff_ids"] == candidate_data["used_handoff_ids"]
        assert provenance["used_finding_ids"] == candidate_data["used_finding_ids"]
        assert set(provenance["used_handoff_ids"]) <= run.received["responder"].keys()
        assert set(provenance["used_finding_ids"]) <= run.findings["responder"].keys()
        assert not set(provenance["used_handoff_ids"]) & run.received["verifier"].keys()
        assert not set(provenance["used_finding_ids"]) & run.findings["verifier"].keys()
        assert "author_usage_provenance" not in run.context["responder"]
        assert run.material_packet.handoff_id in provenance["used_handoff_ids"]
        wrong_author = {**candidate_data, "used_handoff_ids": list(action.used_handoff_ids),
                        "used_finding_ids": list(action.used_finding_ids)}
        with pytest.raises(env.runner.InvalidDecision) as rejected:
            run.validate_used(wrong_author, "responder", required_packet=run.material_packet)
        assert rejected.value.code == "INVALID_REF"
        with pytest.raises(env.runner.InvalidDecision) as rejected:
            run.validate_used(candidate_data, "verifier", required_packet=run.review_packet)
        assert rejected.value.code == "INVALID_REF"
        seen.append(deepcopy(provenance))
        return original_review(run, action)
    env.patch.setattr(env.runner._Run, "review", inspect_review)
    calls = fake_http(env, receipt, provider(revise=True))
    env.runner.execute_investigation(receipt["job_id"])
    inv = env.detail(receipt)
    assert inv["status"] == "succeeded" and inv["budget"]["counts"]["revisions"] == 1
    candidates = inv["attempts"][0]["candidates"]
    assert len(seen) == len(candidates) == 2
    assert [p["candidate_id"] for p in seen] == [c["candidate_id"] for c in candidates]
    assert [p["candidate_hash"] for p in seen] == [c["candidate_hash"] for c in candidates]
    assert seen[0]["candidate_hash"] != seen[1]["candidate_hash"]
    assert [c["context"]["author_usage_provenance"] for c in calls if c["phase"] == "review"] == seen
    assert inv["result_hash"] == seen[-1]["candidate_hash"]


def test_investigation_tool_cap_contract_and_server_guard(env):
    receipt = env.create("response")
    normal = provider(extra_review_read=True)
    stages = []
    original_contract = env.runner._Run.action_contract
    def capture_contract(run):
        contract = original_contract(run)
        stages.append((run.phase, run.investigation_tools, deepcopy(contract)))
        return contract
    env.patch.setattr(env.runner._Run, "action_contract", capture_contract)
    count = 0
    def decide(inputs):
        nonlocal count
        count += 1
        if count == 1:return tool("read_sources", source_ids=["M01"])
        if count == 2:return tool("read_duplicates", source_id="M01")
        if count == 3:return tool("read_actions")  # 合法工具但调查第三次，必须在执行前拒绝
        return normal(inputs)
    calls = fake_http(env, receipt, decide)
    env.runner.execute_investigation(receipt["job_id"])
    inv = env.detail(receipt)
    assert inv["status"] == "succeeded" and inv["result"]
    assert len(calls) == 8
    corrections = [s["details"] for s in inv["steps"] if s["kind"] == "correction"]
    assert len(corrections) == 1 and corrections[0]["code"] == "INVALID_ACTION"
    assert "tool" not in corrections[0]["legal_actions"] and "handoff" in corrections[0]["legal_actions"]
    tools = [s for s in inv["steps"] if s["kind"] == "tool"]
    assert [(s["role"], s["details"]["name"]) for s in tools] == [
        ("verifier", "read_sources"), ("verifier", "read_duplicates"),
        ("responder", "read_actions"), ("verifier", "read_sources")]
    assert inv["budget"]["counts"]["tools"] == 5  # 四次模型工具 + 一次系统复核读取
    assert any(phase == "investigate" and used == 1 and "tool" in c["legal_actions"] for phase, used, c in stages)
    assert all("tool" not in c["legal_actions"] for phase, used, c in stages if phase == "investigate" and used == 2)
    assert all(used == 2 and "tool" in c["legal_actions"] for phase, used, c in stages if phase in ("draft", "review"))


def test_live_disabled_does_not_fallback(env):
    env.patch.delenv("OPINION_ALLOW_PAID")
    receipt = env.create()
    env.runner.execute_investigation(receipt["job_id"])
    inv = env.detail(receipt)
    assert inv["stop_reason"]["code"] == "MODEL_BUDGET_NOT_AUTHORIZED"
    assert not inv["budget"]["requests"] and inv["result"] is None and inv["agent_mode"] == "live"


def test_tool_failure_records_safe_attempt(env):
    receipt = env.create()
    fake_http(env, receipt, provider())
    def broken(*args, **kwargs):
        raise RuntimeError("PRIVATE_TOOL_ERROR")
    env.patch.setattr(env.runner, "execute_tool", broken)
    env.runner.execute_investigation(receipt["job_id"])
    inv = env.detail(receipt)
    assert inv["status"] == "failed" and inv["result"] is None
    step = next(s for s in inv["steps"] if s["kind"] == "tool_failed")
    assert step["details"] == {"name": "read_sources", "args": {"source_ids": ["M01"]}, "code": "TOOL_FAILED"}
    assert "PRIVATE_TOOL_ERROR" not in json.dumps(inv)
