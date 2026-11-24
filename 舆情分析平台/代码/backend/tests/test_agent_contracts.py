"""B1契约检查：纯数据解析，不导入运行器、数据库或HTTP客户端。"""
import json

import pytest
from pydantic import ValidationError

from app.agent_schemas import AgentDecision, CandidateEnvelope, InvestigationInput


HASH = "a" * 64  # 合成hash，只验证格式，不声称与任何原文匹配。
REF = {"source_id": "M01", "raw_hash": HASH, "quote": "反馈 发热"}


def candidate(scenario="response"):
    kinds = {"dispute": ["focus"], "check": ["assessment"], "response": ["response", "action"]}
    return {
        "scenario": scenario,
        "answer_sections": [
            {"kind": kind, "nature": "suggestion", "text": "建议核对原始反馈。"}
            for kind in kinds[scenario]
        ],
        "evidence_refs": [dict(REF)],
        "metric_refs": [{"metric_ref": "period.unknown"}],
        "unknowns": ["原因尚待核实"], "limitations": ["只覆盖冻结样本"],
        "used_handoff_ids": ["H1"], "used_finding_ids": ["F1"],
        "stop_reason": None,
    }


def handoff():
    return {
        "action": "handoff", "to": "responder",
        "packet": {
            "handoff_id": "H1", "from": "verifier", "to": "responder",
            "snapshot_hash": HASH, "task": "按核对材料拟定建议",
            "findings": [{
                "finding_id": "F1", "text": "样本记录了一项反馈。",
                "nature": "source_statement", "support": "insufficient",
                "evidence_refs": [dict(REF)],
            }],
            "evidence_refs": [dict(REF)], "pending_tasks": ["保持归因表述"],
        },
    }


def review(verdict="pass"):
    return {
        "action": "review", "candidate_id": "C1", "candidate_hash": HASH,
        "verdict": verdict, "issues": [] if verdict == "pass" else ["需补来源归因"],
        "used_handoff_ids": ["H1"], "used_finding_ids": ["F1"],
    }


def test_typical_protocol_and_json_schema():
    tools = [
        ("read_metrics", {"scope": "risk"}),
        ("read_analysis", {"kind": "opinions"}),
        ("find_evidence", {"keywords": ["发热"], "page_size": 10}),
        ("find_evidence", {"opinion_id": "G1"}),
        ("read_sources", {"source_ids": ["M01"]}),
        ("read_duplicates", {"source_id": "M01"}),
        ("read_actions", {}),
    ]
    decisions = [{"action": "tool", "name": name, "args": args} for name, args in tools]
    decisions += [handoff(), *[review(v) for v in ("pass", "revise", "reject")]]
    decisions += [{"action": "finish", "candidate": candidate(s)} for s in ("dispute", "check", "response")]
    decisions += [{"action": "stop", "code": "SCOPE_MISMATCH", "summary": "问题范围与冻结范围不同"}]
    for payload in decisions:
        decision = AgentDecision.model_validate_json(json.dumps(payload, ensure_ascii=False))
        serialized = decision.model_dump(mode="json")
        assert serialized["action"] == payload["action"]  # 无root包装层
        assert AgentDecision.model_validate(serialized) == decision
    packet = AgentDecision.model_validate(handoff()).model_dump()["packet"]
    assert packet["from"] == "verifier" and "from_role" not in packet
    assert packet["evidence_refs"][0]["quote"] == REF["quote"]
    envelope = CandidateEnvelope(candidate_id="C1", candidate_hash=HASH, candidate=candidate())
    assert envelope.candidate.used_finding_ids == ["F1"]
    schema = AgentDecision.model_json_schema()
    assert schema["discriminator"]["propertyName"] == "action"
    assert schema["discriminator"]["mapping"]["tool"]["discriminator"]["propertyName"] == "name"
    json.dumps(schema)


@pytest.mark.parametrize("payload", [
    {"action": "publish"},
    {"action": "tool", "name": "sql", "args": {}},
    {"action": "tool", "name": "read_metrics", "args": {"source_ids": ["M01"]}},
    {"action": "tool", "name": "read_actions", "args": {"event_id": "OTHER"}},
    {"action": "tool", "name": "read_sources", "args": {"source_ids": ["M01"] * 6}},
    {"action": "tool", "name": "find_evidence", "args": {"keywords": ["发热"], "page_size": 11}},
    {"action": "tool", "name": "find_evidence", "args": {}},
    {"action": "tool", "name": "find_evidence", "args": {"keywords": ["发热"], "opinion_id": "G1"}},
    {**handoff(), "to": "analyst"},
    {"action": "finish", "candidate": {**candidate(), "candidate_id": "MODEL_ASSIGNED"}},
    {"action": "finish", "candidate": {**candidate(), "availability": "complete"}},
    {**review(), "reviewed_by": "admin"},
    {**review(), "candidate_hash": None},
], ids=["unknown-action", "unknown-tool", "mismatched-args", "scope-override",
        "source-limit", "page-limit", "missing-selector", "ambiguous-selector",
        "handoff-recipient", "model-candidate-id", "model-availability",
        "model-review-authority", "missing-review-binding"])
def test_protocol_rejects_invalid_actions(payload):
    with pytest.raises(ValidationError):
        AgentDecision.model_validate(payload)


def test_scenario_sections_and_citation_contract():
    for scenario in ("dispute", "check", "response"):
        invalid = candidate(scenario)
        invalid["answer_sections"] = [{"kind": "propagation", "nature": "assessment", "text": "范围有限"}]
        with pytest.raises(ValidationError, match="必需"):
            AgentDecision.model_validate({"action": "finish", "candidate": invalid})
    invalid = candidate("check")
    invalid["answer_sections"][0]["nature"] = "source_statement"
    with pytest.raises(ValidationError, match="原文引用"):
        AgentDecision.model_validate({"action": "finish", "candidate": invalid})


def test_entry_and_independent_defaults():
    entry = {"event_id": "E1", "run_id": "R1", "scenario": "check",
             "question": "材料能支持该说法吗？", "agent_mode": "mock", "request_key": "req1"}
    assert InvestigationInput.model_validate(entry).scenario == "check"
    for question in ("", " \n\t", "问" * 1001):
        with pytest.raises(ValidationError):
            InvestigationInput.model_validate({**entry, "question": question})
    first = AgentDecision.model_validate(handoff())
    second = AgentDecision.model_validate(handoff())
    first.root.packet.unknowns.append("新增未知项")
    assert second.root.packet.unknowns == []
