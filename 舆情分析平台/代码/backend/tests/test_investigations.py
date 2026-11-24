"""B2 服务验证，使用临时库、固定基础分析及合成用量。"""
from contextlib import contextmanager
from copy import deepcopy

import pytest
from sqlalchemy import create_engine, event

from app.agent_schemas import CandidateEnvelope, CandidateResult, HandoffPacket


ANALYST = {"id": "analyst-1", "role": "analyst"}
PR = {"id": "pr-1", "role": "pr"}
ADMIN = {"id": "admin-1", "role": "admin"}
TIME = "2026-11-21T08:30:00+00:00"
SETTINGS = {"max_calls": 4, "max_input_tokens": 30000, "max_output_tokens": 900}


@pytest.fixture
def services(tmp_path, monkeypatch):
    # 首次导入db前隔离其默认运行目录；即使此前已导入也单独注入本测试的引擎。
    with monkeypatch.context() as local:
        local.setenv("OPINION_RUNTIME", str(tmp_path / "import-runtime"))
        from app import agent_budget, db, investigations

    engine = create_engine("sqlite:///" + str(tmp_path / "opinion.db"))
    event.listen(engine, "connect", db.sqlite_setup)
    monkeypatch.setattr(db, "engine", engine)
    db.meta.create_all(engine)

    source = {
        "id": "M1", "event_id": "E1", "canonical_id": "M1", "source_type": "social",
        "source_id": "SOC", "published_at": TIME, "raw_text": "用户反馈 发热",
    }
    stats = {
        "title": "发热争议", "period": {"raw": 2, "unique": 1},
        "risk": {"auto_level": "B", "effective_level": "B"},
        "timeline": [source],
    }
    with engine.begin() as conn:
        db.put(conn, db.settings, {"id": "1", "model": SETTINGS})
        db.put(conn, db.events, {
            "id": "E1", "topic_id": "T1", "title": "发热争议",
            "disposition": "tracking", "latest_run_id": "R1", "updated_at": TIME,
        })
        db.put(conn, db.events, {"id": "E2", "topic_id": "T2", "title": "其他事件", "disposition": "tracking"})
        db.put(conn, db.runs, {
            "id": "R1", "job_id": "J-old", "topic_id": "T1", "as_of": TIME,
            "start": "2026-11-21T08:00:00+00:00", "end": "2026-11-21T09:00:00+00:00",
            "llm_mode": "mock", "embedding_mode": "fixture", "model": "explicit-fixture",
            "config": {"topic": {"id": "T1", "updated_at": TIME}, "sources": [], "rules": {},
                       "model": {"max_calls": 1, "max_input_tokens": 200, "max_output_tokens": 100}},
            "results": {
                "items": [{**source, "id": "M2"}, {"id": "U1", "raw_text": "未归属内容"}, source],
                "events": {"E1": stats}, "topic": {"period": {"raw": 3, "unknown": 1}},
                "unassigned_ids": ["U1"],
            },
        })
    yield db, investigations, agent_budget
    engine.dispose()


def entry(**changes):
    return {
        "event_id": "E1", "run_id": "R1", "scenario": "check", "question": "原文支持什么？",
        "agent_mode": "mock", "request_key": "once", **changes,
    }


@contextmanager
def error(code, status):
    from app.agent_budget import InvestigationError

    with pytest.raises(InvestigationError) as raised:
        yield
    assert raised.value.code == code
    assert raised.value.http_status == status


def reserve(budget, job_id, attempt=1, *, max_tokens=200):
    return budget.reserve_request(
        job_id, attempt, model="test-model", request_bytes=b'{"messages":[],"max_tokens":200}',
        max_tokens=max_tokens, prompt_version="p1", tools_version="t1", schema_version="s1",
    )


def candidate(*, text="需要核对记录。", unknowns=None):
    return CandidateResult.model_validate({
        "scenario": "check",
        "answer_sections": [{"kind": "assessment", "nature": "assessment", "text": text}],
        "unknowns": unknowns or [],
        "used_handoff_ids": [],
        "used_finding_ids": [],
    })


def test_creation_permission_idempotency_and_isolated_snapshot(services, monkeypatch):
    db, service, _ = services
    for actor, request in [(ANALYST, entry(scenario="response")), (ADMIN, entry())]:
        with error("FORBIDDEN", 403):
            service.create_investigation(actor, request)
    with error("INVALID_SCENARIO", 422):
        service.create_investigation(PR, entry(scenario="other"))
    with error("SCOPE_MISMATCH", 422):
        service.create_investigation(PR, entry(event_id="E2"))
    assert service.create_investigation(PR, entry(scenario="response"))["status"] == "queued"

    receipt = service.create_investigation(ANALYST, entry())
    first = service.get_investigation(ADMIN, receipt["investigation_id"])
    assert first["status"] == "queued" and first["snapshot"]["event"]["disposition"] == "tracking"
    assert [row["id"] for row in first["snapshot"]["evidence"]] == ["M1", "M2"]
    assert first["snapshot"]["evidence"][0]["raw_hash"] == db.digest("用户反馈 发热")
    assert first["snapshot"]["unassigned_ids"] == ["U1"]
    assert first["budget"]["limits"] == {
        "requests": 4, "input_tokens": 30000, "output_tokens": 900,
        "decisions": 16, "tools": 10, "revisions": 1, "attempts": 2,
    }
    assert first["snapshot"]["config"]["model"]["max_calls"] == 1
    assert service.list_investigations(PR, "E1", limit=1)[0]["id"] == first["id"]
    alternate_snapshot = deepcopy(first["snapshot"])
    alternate_snapshot.update(frozen_at="later", budget={"requests": 7})
    alternate_snapshot["config"]["model"]["max_calls"] = 40
    assert service.snapshot_fingerprint(alternate_snapshot) == first["snapshot_hash"]
    first["snapshot"]["evidence"][0]["raw_text"] = "修改读取副本"
    assert service.get_investigation(PR, first["id"])["snapshot"]["evidence"][0]["raw_text"] == "用户反馈 发热"

    with monkeypatch.context() as local:
        def unexpected_snapshot(*args):
            pytest.fail("同键同内容再次冻结")

        local.setattr(service, "build_snapshot", unexpected_snapshot)
        assert service.create_investigation(ANALYST, entry()) == receipt
        with error("REQUEST_CONFLICT", 409):
            service.create_investigation(ANALYST, entry(question="变更问题"))

    original_put = db.put

    def reject_job(conn, table, value):
        if table is db.jobs:
            raise RuntimeError("模拟入队失败")
        return original_put(conn, table, value)

    with monkeypatch.context() as local:
        local.setattr(db, "put", reject_job)
        with pytest.raises(RuntimeError, match="模拟入队失败"):
            service.create_investigation(ANALYST, entry(request_key="rollback"))
    with db.engine.connect() as conn:
        assert len(db.all_rows(conn, db.investigations)) == 2


def test_retry_permission_and_shared_execution_limits(services):
    _, service, budget = services
    receipt = service.create_investigation(PR, entry(scenario="response"))
    job_id = receipt["job_id"]
    first = service.claim(job_id)
    assert first["attempt"] == 1 and service.claim(job_id) is None
    for name in ("decisions", "tools", "revisions"):
        assert budget.consume(job_id, 1, name) == 1
    service.fail(job_id, 1, code="MODEL_INVALID", message="回放动作无效")
    for actor in (ADMIN, ANALYST, {**PR, "role": "analyst"}, {**PR, "id": "other-pr"}):
        with error("FORBIDDEN", 403):
            service.retry_failed(actor, job_id)
    assert service.retry_failed(PR, job_id)["status"] == "queued"
    second = service.claim(job_id)
    assert second["attempt"] == 2
    investigation = second["investigation"]
    assert investigation["snapshot"] == first["investigation"]["snapshot"]
    assert investigation["attempts"][0]["stop_reason"]["code"] == "MODEL_INVALID"
    assert investigation["budget"]["counts"] == {"decisions": 1, "tools": 1, "revisions": 1}
    with error("INVESTIGATION_NOT_READY", 409):
        budget.consume(job_id, 1, "tools")
    with error("STEP_LIMIT", 409):
        budget.consume(job_id, 2, "revisions")
    for name, limit in (("decisions", 16), ("tools", 10)):
        for count in range(2, limit + 1):
            assert budget.consume(job_id, 2, name) == count
        with error("STEP_LIMIT", 409):
            budget.consume(job_id, 2, name)
    service.fail(job_id, 2, code="STEP_LIMIT", message="决策步数已用尽")
    with error("ATTEMPT_LIMIT", 409):
        service.retry_failed(PR, job_id)


def test_reservation_settlement_recovery_and_overage(services):
    _, service, budget = services
    receipt = service.create_investigation(ANALYST, entry(agent_mode="live"))
    job_id = receipt["job_id"]
    service.claim(job_id)
    with error("BUDGET_EXCEEDED", 409):
        reserve(budget, job_id, max_tokens=901)
    reserved = reserve(budget, job_id)
    stored = service.get_execution(job_id, 1)["investigation"]["budget"]["requests"]
    assert stored == [reserved] and not stored[0]["usage_known"]
    assert reserved["reserved"]["input_tokens"] == budget.INPUT_MARGIN + len(b'{"messages":[],"max_tokens":200}')
    assert stored[0]["model"] == "test-model" and stored[0]["versions"] == {"prompt": "p1", "tools": "t1", "schema": "s1"}
    request_id = reserved["request_id"]
    settled = budget.settle_request(job_id, 1, request_id, input_tokens=100, output_tokens=60)
    assert budget.settle_request(job_id, 1, request_id, input_tokens=100, output_tokens=60) == settled
    with error("REQUEST_CONFLICT", 409):
        budget.settle_request(job_id, 1, request_id, input_tokens=100, output_tokens=61)
    unknown = reserve(budget, job_id)
    assert budget.settle_request(job_id, 1, unknown["request_id"], input_tokens=2)["status"] == "unknown"
    pending = reserve(budget, job_id)
    assert len({request_id, unknown["request_id"], pending["request_id"]}) == 3
    assert service.recover_running() == [job_id]
    details = service.get_investigation(ADMIN, receipt["investigation_id"])
    assert details["status"] == "failed" and details["stop_reason"]["code"] == "WORKER_RESTARTED"
    ledger = details["budget"]["requests"]
    assert ledger[0]["settlement_conflict"]["reported_usage"]["output_tokens"] == 61
    assert [item["status"] for item in ledger] == ["settled", "unknown", "unknown"]
    assert ledger[2]["unknown_reason"] == "WORKER_RESTARTED"
    progress = details["budget_progress"]
    assert not progress["usage_known"]
    assert progress["used"]["input_tokens"] == 100 + unknown["reserved"]["input_tokens"] + pending["reserved"]["input_tokens"]
    assert progress["used"]["output_tokens"] == 460 and progress["remaining"]["requests"] == 1

    service.retry_failed(ANALYST, job_id)
    service.claim(job_id)
    last = reserve(budget, job_id, 2)
    with error("INVALID_REF", 422):
        budget.settle_request(job_id, 2, pending["request_id"], input_tokens=18, output_tokens=10)
    over = budget.settle_request(job_id, 2, last["request_id"], input_tokens=0, output_tokens=201)
    assert over["overage"] and over["usage"] == {"input_tokens": 0, "output_tokens": 201}
    with error("BUDGET_EXCEEDED", 409):
        reserve(budget, job_id, 2)
    service.fail(job_id, 2, code="MODEL_INVALID", message="不得覆盖账本超额原因")
    details = service.get_investigation(ADMIN, receipt["investigation_id"])
    assert details["stop_reason"]["code"] == "BUDGET_EXCEEDED"
    assert details["budget_progress"]["used"]["output_tokens"] == 661
    assert details["budget_progress"]["remaining"]["requests"] == 0


def test_terminal_candidate_integrity_and_atomicity(services, monkeypatch):
    db, service, budget = services
    receipt = service.create_investigation(ANALYST, entry())
    job_id = receipt["job_id"]
    first = service.claim(job_id)
    with error("INVALID_INPUT", 422):
        reserve(budget, job_id)
    result = candidate()
    original = service.store_candidate(job_id, 1, result)
    result.answer_sections[0].text = "输入对象已改变"
    assert original.candidate.answer_sections[0].text == "需要核对记录。"
    original.candidate.answer_sections[0].text = "候选对象已改变"
    with error("INVALID_REF", 422):
        service.complete(job_id, 1, original, availability="complete")
    with error("STEP_LIMIT", 409):
        service.store_candidate(job_id, 1, result)
    service.append_step(job_id, 1, role="verifier", kind="tool", summary="读取业务记录", details={"sources": ["M1"]})
    with error("STEP_LIMIT", 409):
        service.append_step(job_id, 1, role="verifier", kind="tool", summary="过大详情", details={"text": "舆情" * 3000})
    budget.consume(job_id, 1, "revisions")
    revised = service.store_candidate(job_id, 1, candidate(unknowns=["原因待核实"]))
    packet = HandoffPacket.model_validate({
        "handoff_id": "H1", "from": "analyst", "to": "verifier",
        "snapshot_hash": first["investigation"]["snapshot_hash"], "task": "保存测试交接",
    })
    handoff = service.append_handoff(job_id, 1, packet, candidate=revised)
    assert handoff["candidate_hash"] == revised.candidate_hash and handoff["packet"]["from"] == "analyst"
    view = service.get_execution(job_id, 1)["investigation"]
    prior = CandidateEnvelope.model_validate(view["attempts"][0]["candidates"][0])
    with error("INVALID_REF", 422):
        service.complete(job_id, 1, prior, availability="complete")
    with error("INVALID_INPUT", 422):
        service.complete(job_id, 1, revised, availability="complete")

    original_put = db.put

    def reject_terminal_job(conn, table, value):
        if table is db.jobs and value["status"] == "succeeded":
            raise RuntimeError("模拟任务终态写入失败")
        return original_put(conn, table, value)

    with monkeypatch.context() as local:
        local.setattr(db, "put", reject_terminal_job)
        with pytest.raises(RuntimeError, match="模拟任务终态写入失败"):
            service.complete(job_id, 1, revised, availability="limited")
    view = service.get_execution(job_id, 1)["investigation"]
    assert view["result"] is None and view["availability"] == "unavailable"
    assert service.complete(job_id, 1, revised, availability="limited")["status"] == "succeeded"
    assert service.recover_running() == []
    with error("INVESTIGATION_NOT_READY", 409):
        service.fail(job_id, 1, code="MODEL_INVALID", message="旧尝试不可覆写终态")
    view = service.get_investigation(ADMIN, receipt["investigation_id"])
    assert view["status"] == "succeeded" and view["availability"] == "limited"
    assert view["result_hash"] == revised.candidate_hash == db.digest(view["result"])
    assert view["steps"][0]["details"] == {"sources": ["M1"]}


def test_report_snapshot_rechecks_in_callers_transaction(services):
    db, service, _ = services
    receipt = service.create_investigation(ANALYST, entry())
    with service.immediate_transaction() as conn:
        investigation = service.get_investigation(ANALYST, receipt["investigation_id"], conn=conn)
        scope = {"event_id": "E1", "run_id": "R1"}
        assert service.require_current_snapshot(conn, investigation, **scope)["statistics"]["risk"]["effective_level"] == "B"
        db.put(conn, db.settings, {"id": "1", "model": {"max_calls": 10, "max_input_tokens": 80000, "max_output_tokens": 20000}})
        event_row = db.get(conn, db.events, "E1")
        event_row.update(latest_run_id="newer-run", updated_at="later")
        db.put(conn, db.events, event_row)
        service.require_current_snapshot(conn, investigation, **scope)
        with error("SCOPE_MISMATCH", 422):
            service.require_current_snapshot(conn, investigation, event_id="E1", run_id="newer-run")

        run = db.get(conn, db.runs, "R1")
        run["results"]["events"]["E1"]["risk"]["effective_level"] = "A"
        db.put(conn, db.runs, run)
        with error("STALE_INVESTIGATION", 409):
            service.require_current_snapshot(conn, investigation, **scope)
        run["results"]["events"]["E1"]["risk"]["effective_level"] = "B"
        db.put(conn, db.runs, run)
        service.require_current_snapshot(conn, investigation, **scope)

        edited = deepcopy(run)
        edited["results"]["items"][0]["raw_text"] = "同run原文发生变化"
        db.put(conn, db.runs, edited)
        with error("STALE_INVESTIGATION", 409):
            service.require_current_snapshot(conn, investigation, **scope)
        db.put(conn, db.runs, run)

        db.put(conn, db.actions, {
            "id": "ACT1", "event_id": "E1", "run_id": "R1", "request_key": "review-1",
            "created_at": TIME, "type": "risk_review", "level": "B", "reason": "保留等级并补核实依据",
            "evidence_ids": ["M1"], "actor_id": PR["id"],
        })
        with error("STALE_INVESTIGATION", 409):
            service.require_current_snapshot(conn, investigation, **scope)
    assert service.create_investigation(ANALYST, entry()) == receipt
    fresh = service.create_investigation(ANALYST, entry(request_key="new-after-review"))
    refreshed = service.get_investigation(ADMIN, fresh["investigation_id"])
    assert refreshed["snapshot"]["actions"][0]["id"] == "ACT1"
    assert refreshed["budget"]["limits"]["requests"] == 10
