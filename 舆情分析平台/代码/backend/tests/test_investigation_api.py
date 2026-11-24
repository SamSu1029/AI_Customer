"""B4 HTTP/worker集成，使用临时SQLite、固定回放与合成用量。"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event


EVENT = "E001"
EVENT_URL = f"/api/events/{EVENT}"
INVESTIGATIONS_URL = EVENT_URL + "/investigations"
QUESTIONS = {
    "check": "现有材料能否支持产品存在安全问题？",
    "response": "根据当前证据拟定回应与下一步行动。",
}


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    path = tmp_path / "runtime"
    monkeypatch.setenv("OPINION_RUNTIME", str(path))
    from app import agent_budget, db, investigations, main, reporting, worker

    path.mkdir(exist_ok=True)
    engine = create_engine("sqlite:///" + str(path / "opinion.db"))
    event.listen(engine, "connect", db.sqlite_setup)
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(db, "RUNTIME", path)
    with TestClient(main.app) as client:
        login(client)
        yield client, worker, db, investigations, agent_budget, reporting
    engine.dispose()


def login(client, role="analyst"):
    response = client.post("/api/auth/login", json={"username": role, "password": "Demo2026!"})
    assert response.status_code == 200, response.text
    client.headers["X-CSRF-Token"] = response.json()["csrf"]


def assert_error(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["code"] == code, response.text


def queued(response):
    assert response.status_code == 202, response.text
    return response.json()


def finish(client, worker, receipt):
    job_id = receipt["job_id"]
    assert worker.process_one()
    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["status"] == "succeeded", job
    return job["result_ref"]["id"]


def setup_run(client, worker):
    fixture = client.get("/api/fixtures/raw")
    assert fixture.status_code == 200 and len(fixture.json()) == 14
    finish(client, worker, queued(client.post("/api/imports", json={
        "rows": fixture.json(), "request_key": "b4-import",
    })))
    return finish(client, worker, queued(client.post("/api/topics/T001/runs", json={
        "start": "2026-11-20T09:00:00+08:00", "end": "2026-11-20T11:00:00+08:00",
        "request_key": "b4-base-run",
    })))


def investigation_input(run_id, scenario, key, *, mode="mock"):
    return {"run_id": run_id, "scenario": scenario, "question": QUESTIONS[scenario],
            "agent_mode": mode, "request_key": key}


def test_real_mock_worker_and_draft_adoption(runtime):
    client, worker, _, _, _, _ = runtime
    run_id = setup_run(client, worker)
    body = investigation_input(run_id, "response", "b4-response")
    assert_error(client.post(INVESTIGATIONS_URL, json=body), 403, "FORBIDDEN")
    assert_error(client.post(INVESTIGATIONS_URL, json={**body, "event_id": "E-else"}), 422, "SCOPE_MISMATCH")
    login(client, "pr")
    token = client.headers["X-CSRF-Token"]
    client.headers["X-CSRF-Token"] = "wrong"
    assert_error(client.post(INVESTIGATIONS_URL, json=body), 403, "CSRF")
    client.headers["X-CSRF-Token"] = token
    receipt = queued(client.post(INVESTIGATIONS_URL, json=body))
    inv_id = receipt["investigation_id"]
    url = f"/api/investigations/{inv_id}"
    assert queued(client.post(INVESTIGATIONS_URL, json={**body, "event_id": EVENT})) == receipt
    assert_error(client.post(url + "/adopt-draft"), 409, "INVESTIGATION_NOT_READY")
    assert finish(client, worker, receipt) == inv_id
    final = client.get(url).json()
    assert final["status"] == "succeeded" and final["availability"] == "limited"
    assert final["can_adopt_draft"] and final["agent_model"] == "explicit-fixture-agent-v1"
    assert final["base_llm_mode"] == "mock" and final["embedding_mode"] == "fixture"
    assert final["budget"]["used"]["attempts"] == 1 and final["budget"]["used"]["requests"] == 0
    assert any(step["kind"] == "review" and step["details"]["verdict"] == "pass" for step in final["steps"])
    assert final["handoffs"] and all("findings" not in handoff["packet"] for handoff in final["handoffs"])
    assert final["source_evidence"][0]["raw_text"]

    assert_error(client.post(url + "/adopt-draft", json={"review": True}), 422, "INVALID_INPUT")
    adopted = client.post(url + "/adopt-draft").json()
    assert adopted["created"] and adopted["draft_id"]
    draft = client.get(EVENT_URL).json()["drafts"][-1]
    assert draft["id"] == adopted["draft_id"] and draft["job_id"] is None
    assert draft["review_status"] == "draft"
    expected = [para["text"] for para in final["result"]["answer_sections"] if para["kind"] in ("response", "action")]
    assert [para["text"] for para in draft["body"]["paragraphs"]] == expected
    origin = draft["origin"]
    assert origin["result_hash"] == final["result_hash"] and origin["evidence_snapshot"]
    assert origin["limitations"] and origin["unknowns"] and origin["stop_reason"]
    assert draft["usage"]["calls"] == origin["investigation_usage"]["calls"] == 0

    draft_url = f'/api/drafts/{draft["id"]}'
    review = client.patch(draft_url, json={"updated_at": draft["updated_at"], "review": True}).json()
    assert review["review_status"] == "reviewed"
    edited = client.patch(draft_url, json={"updated_at": review["updated_at"], "text": "此句为人工新增。"}).json()
    assert edited["origin"] == origin and edited["review_status"] == "draft"
    assert edited["body"]["paragraphs"] == [{"text": "此句为人工新增。", "evidence_ids": []}]
    assert edited["human_edited"] and "另行核实" in edited["provenance_note"]
    assert client.post(url + "/adopt-draft", json={}).json() == {"draft_id": draft["id"], "created": False}
    assert client.get(EVENT_URL).json()["drafts"] == [edited]
    for role in ("analyst", "admin"):
        login(client, role)
        assert client.get(INVESTIGATIONS_URL, params={"limit": 1}).json()[0]["id"] == inv_id
        assert client.get(url).json()["can_adopt_draft"] is False
        assert_error(client.post(url + "/adopt-draft"), 403, "FORBIDDEN")
    login(client)
    assert_error(client.get(f'/api/jobs/{receipt["job_id"]}'), 403, "FORBIDDEN")
    report_job = queued(client.post("/api/reports", json={
        "kind": "event", "event_id": EVENT, "run_id": run_id,
        "investigation_id": inv_id, "request_key": "b4-response-report",
    }))
    report = client.get(f'/api/reports/{finish(client, worker, report_job)}').json()
    response_section = report["markdown"].split("## 应对与处置建议", 1)[1].split("## 来源与覆盖限制", 1)[0]
    assert all(text in response_section for text in expected)
    assert [paragraph["kind"] for paragraph in report["body"]["paragraphs"]] == ["response", "action"]
    client.cookies.clear()
    assert_error(client.get(url), 401, "UNAUTHORIZED")


def test_selected_report_freeze_scope_idempotency_and_zero_generation(runtime, monkeypatch):
    client, worker, db, service, budget, reporting = runtime
    run_id = setup_run(client, worker)
    receipt = queued(client.post(INVESTIGATIONS_URL, json=investigation_input(run_id, "check", "b4-check", mode="live")))
    job_id, inv_id = receipt["job_id"], receipt["investigation_id"]
    selection = {"kind": "event", "run_id": run_id, "event_id": EVENT,
                 "investigation_id": inv_id, "request_key": "b4-report"}
    assert_error(client.post("/api/reports", json=selection), 409, "INVESTIGATION_NOT_READY")
    assert_error(client.post("/api/reports", json={**selection, "kind": "period"}), 422, "REPORT_KIND")
    claimed = service.claim(job_id)
    source = claimed["investigation"]["snapshot"]["evidence"][0]
    ref = {"source_id": source["id"], "raw_hash": source["raw_hash"], "quote": source["raw_text"]}
    from app.agent_schemas import CandidateResult

    candidate = CandidateResult.model_validate({
        "scenario": "check",
        "answer_sections": [
            {"kind": "propagation", "nature": "assessment", "text": "传播测试段"},
            {"kind": "focus", "nature": "source_statement", "text": "焦点测试段", "evidence_refs": [ref]},
            {"kind": "assessment", "nature": "assessment", "text": "材料判断测试段",
             "metric_refs": [{"metric_ref": "period.raw"}]},
        ],
        "unknowns": ["具体原因未核实"], "limitations": ["仅有固定合成样本"],
        "used_handoff_ids": [], "used_finding_ids": [],
    })
    request = budget.reserve_request(
        job_id, 1, model="synthetic-usage-model", request_bytes=b'{"test":true}', max_tokens=200,
        prompt_version="p-test", tools_version="t-test", schema_version="s-test",
    )
    budget.settle_request(job_id, 1, request["request_id"], input_tokens=83, output_tokens=17)
    result = service.store_candidate(job_id, 1, candidate)
    service.complete(job_id, 1, result, availability="limited", stop_code="LIMITED_EVIDENCE")
    url = f"/api/investigations/{inv_id}"
    assert client.get(url).json()["metric_values"] == {"period.raw": 14}
    login(client, "pr")
    assert_error(client.post("/api/reports", json=selection), 403, "FORBIDDEN")
    assert_error(client.post(url + "/adopt-draft"), 422, "INVALID_SCENARIO")
    login(client)
    assert_error(client.post("/api/reports", json={**selection, "event_id": "E-else"}), 422, "SCOPE_MISMATCH")
    report_job = queued(client.post("/api/reports", json=selection))
    assert_error(client.post("/api/reports", json={**selection, "investigation_id": "INV-other"}), 409, "REQUEST_CONFLICT")

    review = client.post(EVENT_URL + "/actions", json={
        "type": "risk_review", "run_id": run_id, "level": "B", "reason": "同一运行的人工复核",
        "evidence_ids": [source["id"]], "request_key": "risk-b4",
    })
    assert review.status_code == 200, review.text
    assert queued(client.post("/api/reports", json=selection)) == report_job
    assert_error(client.post("/api/reports", json={**selection, "request_key": "after-review"}), 409, "STALE_INVESTIGATION")

    def unexpected_model(*args, **kwargs):
        pytest.fail("选中研判的报告构造了ModelClient")

    monkeypatch.setattr(reporting, "ModelClient", unexpected_model)
    report_id = finish(client, worker, report_job)
    assert queued(client.post("/api/reports", json=selection)) == {**report_job, "status": "succeeded"}
    report_url = f"/api/reports/{report_id}"
    report = client.get(report_url).json()
    markdown = report["markdown"]
    sections = {heading: markdown.split("## " + heading, 1)[1].split("## ", 1)[0] for heading in (
        "传播态势分析", "舆论焦点与观点矩阵", "风险研判结论", "应对与处置建议",
    )}
    assert "传播测试段" in sections["传播态势分析"]
    assert "焦点测试段" in sections["舆论焦点与观点矩阵"]
    assert "材料判断测试段" in sections["风险研判结论"] and "period.raw=14" in sections["风险研判结论"]
    assert "本次研判未形成回应建议" in sections["应对与处置建议"] and "模板建议" in sections["应对与处置建议"]
    assert "当前有效等级 S" in markdown and "同一运行的人工复核" not in markdown
    assert all(item in markdown for item in (
        ref["quote"], ref["raw_hash"], "具体原因未核实", "仅有固定合成样本",
        "LIMITED_EVIDENCE", "synthetic-usage-model", "输入 83 / 输出 17",
    ))
    assert report["frozen_input"]["frozen_at"] and report["frozen_input"]["run_id"] == run_id
    assert report["body"]["paragraphs"][2]["metric_values"] == {"period.raw": 14}
    assert report["usage"] == {"calls": 0, "input_tokens": 0, "output_tokens": 0, "known": True}
    assert report["origin"]["investigation_usage"] == {
        "calls": 1, "input_tokens": 83, "output_tokens": 17, "known": True,
        "request_ids": [request["request_id"]],
    }
    assert report["origin"]["evidence_snapshot"][0]["raw_text"] == ref["quote"]
    assert "材料判断测试段" in reporting.to_html(report)
    assert client.post(report_url + "/review").status_code == 200
    finish(client, worker, queued(client.post(report_url + "/exports", json={"format": "md", "request_key": "b4-md"})))
    download = client.get(report_url + "/files/md")
    assert download.status_code == 200
    assert download.content.decode("utf-8").replace("\r\n", "\n") == markdown
    with db.engine.connect() as conn:
        assert len(db.all_rows(conn, db.reports)) == 1


def test_recovery_retry_scope_and_public_projection(runtime, monkeypatch):
    client, worker, _, service, budget, _ = runtime
    run_id = setup_run(client, worker)
    recovered = queued(client.post(INVESTIGATIONS_URL, json=investigation_input(run_id, "check", "interrupted", mode="live")))
    job_id, inv_id = recovered["job_id"], recovered["investigation_id"]
    final_url, retry_url = f"/api/investigations/{inv_id}", f"/api/jobs/{job_id}/retry"
    service.claim(job_id)
    reservation = budget.reserve_request(
        job_id, 1, model="interrupted-synthetic", request_bytes=b'{"test":true}', max_tokens=200,
        prompt_version="p-test", tools_version="t-test", schema_version="s-test",
    )
    from app.agent_schemas import CandidateResult, HandoffPacket

    step = service.get_execution(job_id, 1)["investigation"]
    candidate = service.store_candidate(job_id, 1, CandidateResult.model_validate({
        "scenario": "check", "answer_sections": [
            {"kind": "assessment", "nature": "assessment", "text": "PRIVATE_CANDIDATE_BODY"},
        ], "used_handoff_ids": [], "used_finding_ids": [],
    }))
    service.append_handoff(job_id, 1, HandoffPacket.model_validate({
        "from": "analyst", "to": "verifier", "handoff_id": "TEST-H1",
        "task": "待核对", "snapshot_hash": step["snapshot_hash"],
        "findings": [{"finding_id": "TEST-F1", "nature": "assessment", "text": "PRIVATE_CANDIDATE_BODY"}],
    }), candidate=candidate)
    service.append_step(job_id, 1, role="verifier", kind="started", summary="合成执行记录", details={
        "model": "interrupted-synthetic", "system_prompt": "PRIVATE_PROMPT",
        "versions": {"prompt": "p-test", "unexpected": "PRIVATE_PROMPT"},
    })

    successful = queued(client.post(INVESTIGATIONS_URL, json=investigation_input(run_id, "check", "stable")))
    assert finish(client, worker, successful) == successful["investigation_id"]
    worker.recover()
    successful_detail = client.get(f'/api/investigations/{successful["investigation_id"]}').json()
    assert successful_detail["status"] == "succeeded" and successful_detail["result_hash"]
    response = client.get(final_url)
    assert "PRIVATE_CANDIDATE_BODY" not in response.text and "PRIVATE_PROMPT" not in response.text
    failed = response.json()
    assert failed["status"] == "failed" and failed["result"] is None and failed["availability"] == "unavailable"
    assert failed["can_retry"] and failed["stop_reason"]["code"] == "WORKER_RESTARTED"
    assert failed["budget"]["requests"][0]["status"] == "unknown" and not failed["budget"]["usage_known"]
    assert failed["budget"]["used"]["input_tokens"] == reservation["reserved"]["input_tokens"]
    assert failed["handoffs"][0]["packet"]["finding_ids"] == ["TEST-F1"]

    for role in ("admin", "pr"):
        login(client, role)
        assert not client.get(final_url).json()["can_retry"]
        assert_error(client.post(retry_url), 403, "FORBIDDEN")
    login(client)
    assert queued(client.post(retry_url))["status"] == "queued"
    from app import agent_runner

    def fail_runner(_):
        raise RuntimeError("PRIVATE_UNEXPECTED_ERROR")

    monkeypatch.setattr(agent_runner._Run, "run", fail_runner)
    assert worker.process_one()
    response = client.get(final_url)
    assert "PRIVATE_UNEXPECTED_ERROR" not in response.text
    failed = response.json()
    assert failed["status"] == "failed" and failed["stop_reason"]["code"] == "TOOL_FAILED"
    assert failed["budget"]["used"]["attempts"] == 2 and failed["budget"]["used"]["requests"] == 1
    assert failed["attempts"][0]["stop_reason"]["code"] == "WORKER_RESTARTED"
    assert failed["budget"]["requests"][0]["status"] == "unknown"
    assert_error(client.post(retry_url), 409, "ATTEMPT_LIMIT")
