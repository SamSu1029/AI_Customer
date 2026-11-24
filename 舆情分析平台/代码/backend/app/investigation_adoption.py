"""研判公开投影与人工采纳。业务结果和依据以持久化研判为准。"""
from pydantic import ValidationError

from . import agent_budget, db, investigations, reporting
from .agent_budget import InvestigationError
from .agent_schemas import AgentDecision, CandidateResult


_VERSIONS = ("prompt", "tools", "schema")
_STEP_FIELDS = {
    "started": ("agent_mode", "base_llm_mode", "embedding_mode", "model", "versions"),
    "tool": ("name", "args", "total", "truncated", "sources", "sources_count", "sources_truncated",
             "metric_refs", "metric_refs_count", "metric_refs_truncated"),
    "tool_failed": ("name", "args", "code"),
    "handoff": ("handoff_id", "from", "to", "finding_ids", "source_ids", "candidate_id", "candidate_hash"),
    "candidate": ("candidate_id", "candidate_hash", "used_handoff_ids", "used_finding_ids"),
    "review": ("candidate_id", "candidate_hash", "verdict", "issues", "issues_truncated",
               "used_handoff_ids", "used_finding_ids"),
    "model_call": ("request_id", "model", "usage_known"),
    "correction": ("code",),
    "stop": ("model_code", "summary"),
}


def _fields(data, keys):
    return {key: data[key] for key in keys if key in data}


def _stop(stop):
    return _fields(stop, ("code", "message")) if stop else None


def _final_result(investigation):
    """只认证B2保存的终态结构和指纹。材料支持度由B3核对。"""
    if investigation["status"] != "succeeded" or investigation["availability"] not in ("complete", "limited"):
        return None
    try:
        result = CandidateResult.model_validate(investigation["result"]).model_dump(mode="json")
    except ValidationError:
        return None
    if result["scenario"] != investigation["scenario"] or db.digest(result) != investigation["result_hash"]:
        return None
    return result


def _require_final(investigation):
    result = _final_result(investigation)
    if result is None:
        raise InvestigationError("INVESTIGATION_NOT_READY", "研判尚无可采纳的有效终态结果", 409)
    return result


def _public_step(step):
    kind = step["kind"]
    details = _fields(step["details"], _STEP_FIELDS.get(kind, ()))
    if "versions" in details:
        details["versions"] = _fields(details["versions"], _VERSIONS)
    if "sources" in details:
        details["sources"] = [_fields(ref, ("source_id", "raw_hash")) for ref in details["sources"]]
    if "args" in details:
        try:
            details["args"] = AgentDecision.model_validate({
                "action": "tool", "name": details["name"], "args": details["args"],
            }).root.args.model_dump()
        except (ValidationError, KeyError):
            details.pop("args")
    return {**_fields(step, ("sequence", "attempt", "role", "kind", "summary", "created_at")), "details": details}


def _public_handoff(handoff):
    packet = handoff["packet"]
    # 复核交接的findings可能是候选正文，公开投影只保留材料标识。
    references = [packet, *packet["findings"]]
    return {
        **_fields(handoff, ("attempt", "created_at", "candidate_id", "candidate_hash")),
        "packet": {
            **_fields(packet, ("handoff_id", "from", "to", "snapshot_hash", "task")),
            "finding_ids": [finding["finding_id"] for finding in packet["findings"]],
            "source_ids": list(dict.fromkeys(ref["source_id"] for entry in references for ref in entry["evidence_refs"])),
            "metric_refs": list(dict.fromkeys(ref["metric_ref"] for entry in references for ref in entry["metric_refs"])),
        },
    }


def _public_request(entry):
    usage_fields = ("input_tokens", "output_tokens")
    return {
        **_fields(entry, ("request_id", "attempt", "model", "status", "usage_known",
                          "unknown_reason", "reserved_at", "closed_at", "overage")),
        "versions": _fields(entry["versions"], _VERSIONS),
        "reserved": _fields(entry["reserved"], usage_fields),
        "usage": _fields(entry["usage"], usage_fields) if entry["usage"] is not None else None,
    }


def _runtime(investigation):
    started = [step["details"] for step in investigation["steps"] if step["kind"] == "started"]
    requests = investigation["budget"]["requests"]
    models = list(dict.fromkeys(
        entry["model"] for entry in [*started, *requests] if entry.get("model")
    ))
    latest = requests[-1] if requests else started[-1] if started else {}
    return {
        "agent_model": latest.get("model"),
        "agent_models": models,
        "agent_versions": _fields(latest.get("versions", {}), _VERSIONS),
    }


def _can_retry(user, investigation):
    roles = ("pr",) if investigation["scenario"] == "response" else ("analyst", "pr")
    if (investigation["status"] != "failed" or investigation["created_by"] != user["id"]
            or user["role"] not in roles):
        return False
    try:
        agent_budget.check_retry_budget(investigation)
    except InvestigationError:
        return False
    return True


def investigation_detail(user, investigation_id):
    investigation = investigations.get_investigation(user, investigation_id)
    snapshot = investigation["snapshot"]
    result = _final_result(investigation)
    steps = [_public_step(step) for step in investigation["steps"]]
    handoffs = [_public_handoff(item) for item in investigation["handoffs"]]
    source_ids = {ref["source_id"] for step in steps for ref in step["details"].get("sources", [])}
    source_ids.update(source_id for item in handoffs for source_id in item["packet"]["source_ids"])
    metric_refs = [ref for step in steps for ref in step["details"].get("metric_refs", [])]
    metric_refs.extend(ref for item in handoffs for ref in item["packet"]["metric_refs"])
    if result:
        source_ids.update(ref["source_id"] for ref in reporting.result_references(result, "evidence_refs"))
        metric_refs.extend(ref["metric_ref"] for ref in reporting.result_references(result, "metric_refs"))
    return {
        **_fields(investigation, (
            "id", "job_id", "event_id", "run_id", "created_by", "question", "scenario",
            "agent_mode", "base_llm_mode", "embedding_mode", "created_at", "frozen_at",
            "snapshot_hash", "status", "adopted_draft_id",
        )),
        **_runtime(investigation),
        "scope": _fields(snapshot, ("start", "end", "as_of")),
        "availability": investigation["availability"] if result else "unavailable",
        "result": result,
        "result_hash": investigation["result_hash"] if result else None,
        "steps": steps,
        "handoffs": handoffs,
        "attempts": [{
            **_fields(attempt, ("number", "started_at", "finished_at")),
            "stop_reason": _stop(attempt["stop_reason"]),
        } for attempt in investigation["attempts"]],
        "stop_reason": _stop(investigation["stop_reason"]),
        "source_evidence": reporting.evidence_records(snapshot, source_ids),
        "metric_values": reporting.resolve_metrics(snapshot, metric_refs),
        "budget": {
            "limits": investigation["budget"]["limits"],
            **_fields(investigation["budget_progress"], ("used", "remaining", "usage_known")),
            "stop_reason": _stop(investigation["budget"]["stop_reason"]),
            "requests": [_public_request(entry) for entry in investigation["budget"]["requests"]],
        },
        "can_retry": _can_retry(user, investigation),
        "can_adopt_draft": result is not None and user["role"] == "pr" and investigation["scenario"] == "response",
        "can_use_in_report": result is not None and user["role"] == "analyst",
    }


def _origin(investigation, result):
    snapshot = investigation["snapshot"]
    evidence_refs = reporting.result_references(result, "evidence_refs")
    metric_refs = reporting.result_references(result, "metric_refs")
    progress = investigation["budget_progress"]
    used = progress["used"]
    return {
        **_fields(investigation, ("event_id", "run_id", "question", "scenario", "frozen_at",
                                  "base_llm_mode", "embedding_mode", "agent_mode", "availability",
                                  "snapshot_hash", "result_hash")),
        **_runtime(investigation),
        "type": "investigation",
        "investigation_id": investigation["id"],
        "scope": _fields(snapshot, ("start", "end", "as_of")),
        "evidence_snapshot": reporting.evidence_records(snapshot, {ref["source_id"] for ref in evidence_refs}),
        "evidence_refs": evidence_refs,
        "metric_refs": metric_refs,
        "metric_values": reporting.resolve_metrics(snapshot, (ref["metric_ref"] for ref in metric_refs)),
        "unknowns": result["unknowns"],
        "limitations": result["limitations"],
        "stop_reason": _stop(investigation["stop_reason"]),
        "result_stop_reason": result["stop_reason"],
        "investigation_usage": {
            "calls": used["requests"], "input_tokens": used["input_tokens"], "output_tokens": used["output_tokens"],
            "known": progress["usage_known"],
            "request_ids": [entry["request_id"] for entry in investigation["budget"]["requests"]],
        },
    }


def adopt_draft(user, investigation_id):
    if user["role"] != "pr":
        raise InvestigationError("FORBIDDEN", "仅公关角色可采纳回应草稿", 403)
    with agent_budget.immediate_transaction() as conn:
        investigation = investigations.get_investigation(user, investigation_id, conn=conn)
        if investigation["scenario"] != "response":
            raise InvestigationError("INVALID_SCENARIO", "仅回应场景可采纳为回应草稿")
        result = _require_final(investigation)
        draft_id = "DI" + db.digest([investigation_id, investigation["result_hash"]])
        if db.get(conn, db.drafts, draft_id):
            return {"draft_id": draft_id, "created": False}
        paragraphs = [
            _fields(section, ("text", "evidence_ids"))
            for section in reporting.investigation_paragraphs(result, investigation["snapshot"])
            if section["kind"] in ("response", "action")
        ]
        data = {
            "run_id": investigation["run_id"],
            "body": {"paragraphs": paragraphs},
            "llm_mode": investigation["base_llm_mode"],
            "embedding_mode": investigation["embedding_mode"],
            "origin": _origin(investigation, result),
            "usage": dict(reporting.ZERO_USAGE),
            "review_status": "draft",
            "updated_at": db.now(),
        }
        conn.execute(db.drafts.insert().values(id=draft_id, job_id=None, event_id=investigation["event_id"], data=data))
        row = db.get(conn, db.investigations, investigation_id)
        row["adopted_draft_id"] = draft_id
        db.put(conn, db.investigations, row)
        return {"draft_id": draft_id, "created": True}


def enqueue_report(user, body):
    if user["role"] != "analyst":
        raise InvestigationError("FORBIDDEN", "仅分析师可创建事件专项报告", 403)
    if body.get("kind") != "event":
        raise InvestigationError("REPORT_KIND", "仅事件专项报告可采纳研判")
    key = body.get("request_key")
    if not isinstance(key, str) or not key.strip() or len(key) > 200:
        raise InvestigationError("REQUEST_KEY", "缺少有效请求标识")
    business = {field: body.get(field) for field in ("kind", "run_id", "event_id", "investigation_id")}
    if any(not isinstance(value, str) or not value.strip() or len(value) > 100 for value in business.values()):
        raise InvestigationError("INVALID_INPUT", "需要有效的事件、分析运行和研判标识")
    request_hash = db.digest(business)
    # 共用report操作的旧key命名空间，避免同一个key在采纳与普通报告间产生两份产物。
    scoped_key = user["id"] + ":" + key
    with agent_budget.immediate_transaction() as conn:
        prior = db.all_rows(conn, db.jobs, request_key=scoped_key)
        if prior:
            old = prior[0]
            if old["kind"] != "report" or old.get("request_hash") != request_hash:
                raise InvestigationError("REQUEST_CONFLICT", "同一请求标识对应不同报告内容", 409)
            return {"job_id": old["id"], "status": old["status"]}

        investigation = investigations.get_investigation(user, business["investigation_id"], conn=conn)
        result = _require_final(investigation)
        investigations.require_current_snapshot(
            conn, investigation, event_id=business["event_id"], run_id=business["run_id"],
        )
        payload = {
            **business,
            "frozen": investigation["snapshot"],
            "investigation": {"result": result, "origin": _origin(investigation, result)},
        }
        job = {
            "id": db.uid("J"), "kind": "report", "status": "queued", "created_by": user["id"],
            "request_key": scoped_key, "request_hash": request_hash, "payload_hash": db.digest(payload),
            "payload": payload, "created_at": db.now(), "attempt_count": 0, "attempts": [],
        }
        db.put(conn, db.jobs, job)
        return {"job_id": job["id"], "status": job["status"]}
