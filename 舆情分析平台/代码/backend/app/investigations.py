"""已认证登录用户的研判服务及专用执行生命周期。"""
import json
import re
from contextlib import contextmanager
from copy import deepcopy
from typing import Literal
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.engine import Connection

from . import agent_budget, db, reporting
from .agent_budget import InvestigationError, immediate_transaction
from .agent_schemas import AgentRole, CandidateEnvelope, CandidateResult, HandoffPacket, InvestigationInput


_ROLES = {"analyst", "pr", "admin"}
_MODEL_BUDGET_KEYS = {"max_calls", "max_input_tokens", "max_output_tokens"}
Availability = Literal["complete", "limited"]


@contextmanager
def _read_transaction():
    # 详情涉及两张表，显式建立一致读，避免旧结果与新job状态混读。
    with db.engine.connect() as conn:
        conn.exec_driver_sql("BEGIN")
        yield conn


def _allow(user, roles):
    if not user.get("id") or user.get("enabled") is False or user.get("role") not in roles:
        raise InvestigationError("FORBIDDEN", "当前登录角色无此操作权限", 403)


def _allow_creation(user, scenario):
    _allow(user, {"pr"} if scenario == "response" else {"analyst", "pr"})


def build_snapshot(conn: Connection, event_id: str, run_id: str) -> dict:
    """在调用方事务中重算指定event/run的业务快照，不读取latest_run_id。"""
    event = db.get(conn, db.events, event_id)
    run = db.get(conn, db.runs, run_id)
    if (not event or not run or run["topic_id"] != event["topic_id"]
            or event_id not in run["results"]["events"]):
        raise InvestigationError("SCOPE_MISMATCH", "分析运行不包含此事件或主题不一致")
    try:
        snapshot = reporting.freeze(conn, {"kind": "event", "event_id": event_id, "run_id": run_id})
    except ValueError as exc:
        if str(exc) != "NO_EVIDENCE":
            raise
        raise InvestigationError("SCOPE_MISMATCH", "所选事件在本次运行中没有可冻结的来源") from exc
    snapshot["event_id"] = event_id
    snapshot["event"] = {key: event[key] for key in ("id", "topic_id", "title", "disposition")}
    snapshot["base_model"] = run.get("model")
    snapshot["embedding"] = deepcopy(run.get("embedding"))
    snapshot["config"]["model"] = {
        key: value for key, value in snapshot["config"]["model"].items() if key in _MODEL_BUDGET_KEYS
    }
    for item in snapshot["evidence"]:
        item["raw_hash"] = db.digest(item["raw_text"])
    snapshot["evidence"].sort(key=lambda item: item["id"])
    snapshot["unassigned_ids"].sort()
    for action in snapshot["actions"]:
        action.pop("request_key", None)
        action.pop("payload_hash", None)
    snapshot["actions"].sort(key=lambda action: (action["created_at"], action["id"]))
    return snapshot


def snapshot_fingerprint(snapshot: dict) -> str:
    config = snapshot["config"]
    business_config = {
        **{key: value for key, value in config.items() if key != "model"},
        "topic": {key: value for key, value in config["topic"].items() if key != "updated_at"},
    }
    runtime_keys = {"frozen_at", "budget", "steps", "handoffs", "attempts", "stop_reason"}
    business = {key: value for key, value in snapshot.items() if key not in runtime_keys}
    return db.digest({**business, "config": business_config})


def require_current_snapshot(
    conn: Connection, investigation: dict, *, event_id: str, run_id: str,
) -> dict:
    """返回同口径业务快照。报告方负责在同一短写事务内检查和入队。"""
    if (event_id, run_id) != (investigation["event_id"], investigation["run_id"]):
        raise InvestigationError("SCOPE_MISMATCH", "报告和研判必须采用同一事件和分析运行")
    try:
        current = build_snapshot(conn, event_id, run_id)
    except InvestigationError as exc:
        if exc.code != "SCOPE_MISMATCH":
            raise
        raise InvestigationError("STALE_INVESTIGATION", "研判的业务依据已变化，请新建研判", 409) from exc
    if snapshot_fingerprint(current) != investigation["snapshot_hash"]:
        raise InvestigationError("STALE_INVESTIGATION", "研判的业务依据已变化，请新建研判", 409)
    return current


def _receipt(job, investigation):
    return {"job_id": job["id"], "investigation_id": investigation["id"], "status": job["status"]}


def create_investigation(user: dict, data: InvestigationInput | dict) -> dict:
    """在短写事务中先检查幂等、再冻结和入队，返回任务回执。"""
    try:
        if isinstance(data, InvestigationInput):
            data = data.model_dump()
        request = InvestigationInput.model_validate(data)
    except ValidationError as exc:
        scenario_error = any(error["loc"] == ("scenario",) for error in exc.errors())
        code = "INVALID_SCENARIO" if scenario_error else "INVALID_INPUT"
        raise InvestigationError(code, "研判场景或输入不符合契约") from exc
    _allow_creation(user, request.scenario)
    business = request.model_dump(exclude={"request_key"})
    request_hash = db.digest(business)
    # 旧任务key包含冒号，研判的操作命名空间与旧全局唯一键兼容。
    scoped_key = "investigate-" + db.digest([user["id"], request.request_key])
    with immediate_transaction() as conn:
        prior = db.all_rows(conn, db.jobs, request_key=scoped_key)
        if prior:
            job = prior[0]
            if job["kind"] != "investigate" or job["request_hash"] != request_hash:
                raise InvestigationError("REQUEST_CONFLICT", "同一请求标识对应不同研判内容", 409)
            return _receipt(*agent_budget.load_execution(conn, job["id"]))

        snapshot = build_snapshot(conn, request.event_id, request.run_id)
        config = db.get(conn, db.settings, "1")
        budget = agent_budget.new_budget((config or {}).get("model", {}))
        timestamp = db.now()
        snapshot["frozen_at"] = timestamp
        investigation = {
            **business,
            "id": db.uid("INV"), "job_id": db.uid("J"), "created_by": user["id"],
            "created_at": timestamp, "frozen_at": timestamp,
            "base_llm_mode": snapshot["llm_mode"], "embedding_mode": snapshot["embedding_mode"],
            "snapshot": snapshot, "snapshot_hash": snapshot_fingerprint(snapshot),
            "availability": "unavailable", "result": None, "result_hash": None,
            "steps": [], "handoffs": [], "attempts": [], "budget": budget,
            "stop_reason": None, "adopted_draft_id": None,
        }
        job = {
            "id": investigation["job_id"], "kind": "investigate", "status": "queued",
            "created_by": user["id"], "created_at": timestamp, "attempt_count": 0,
            "request_key": scoped_key, "request_hash": request_hash,
            "payload": {"investigation_id": investigation["id"]},
        }
        db.put(conn, db.investigations, investigation)
        db.put(conn, db.jobs, job)
        return _receipt(job, investigation)


def _detail(conn, investigation_id):
    investigation = db.get(conn, db.investigations, investigation_id)
    if not investigation:
        raise InvestigationError("NOT_FOUND", "研判记录不存在", 404)
    job = db.get(conn, db.jobs, investigation["job_id"])
    if not job or job["kind"] != "investigate":
        raise InvestigationError("NOT_FOUND", "研判任务不存在", 404)
    return {**investigation, "status": job["status"], "budget_progress": agent_budget.budget_progress(investigation)}


def get_investigation(user: dict, investigation_id: str, *, conn: Connection | None = None) -> dict:
    """本机单团队三角色可读取已落库副本；传入conn时由调用方持有事务。"""
    _allow(user, _ROLES)
    if conn is not None:
        return _detail(conn, investigation_id)
    with _read_transaction() as conn:
        return _detail(conn, investigation_id)


def list_investigations(user: dict, event_id: str, *, limit: int = 20) -> list[dict]:
    _allow(user, _ROLES)
    if type(limit) is not int or not 1 <= limit <= 100:
        raise InvestigationError("PAGINATION", "每次可查询1至100项研判")
    table = db.investigations
    created_at = table.c.data["created_at"].as_string()
    query = (
        select(
            table.c.id, table.c.job_id, table.c.event_id, table.c.run_id, table.c.created_by,
            db.jobs.c.status, created_at.label("created_at"),
            *(table.c.data[key].as_string().label(key) for key in (
                "question", "scenario", "agent_mode", "availability",
            )),
        )
        .join(db.jobs, db.jobs.c.id == table.c.job_id)
        .where(table.c.event_id == event_id)
        .order_by(created_at.desc(), table.c.id.desc())
        .limit(limit)
    )
    with _read_transaction() as conn:
        if not db.get(conn, db.events, event_id):
            raise InvestigationError("NOT_FOUND", "事件不存在", 404)
        return [dict(row) for row in conn.execute(query).mappings()]


def _execution_view(job, investigation, attempt):
    return {"job": job, "investigation": investigation, "attempt": attempt}


def claim(job_id: str) -> dict | None:
    """原子领取queued并启动新尝试，返回job/研判副本及整数attempt。"""
    with immediate_transaction() as conn:
        job, investigation = agent_budget.load_execution(conn, job_id)
        if job["status"] != "queued":
            return None
        number = len(investigation["attempts"]) + 1
        if number > investigation["budget"]["limits"]["attempts"]:
            raise InvestigationError("ATTEMPT_LIMIT", "研判已达到尝试次数上限", 409)
        timestamp = db.now()
        investigation["attempts"].append({
            "number": number, "started_at": timestamp, "finished_at": None,
            "stop_reason": None, "candidates": [],
        })
        job.update(
            status="running", stage="investigate", attempt_count=number, started_at=timestamp,
            finished_at=None, error_code=None, error_message=None, result_ref=None,
        )
        db.put(conn, db.investigations, investigation)
        db.put(conn, db.jobs, job)
        return _execution_view(job, investigation, number)


def get_execution(job_id: str, expected_attempt: int) -> dict:
    """读取仍在运行的期望尝试，不持有写事务。"""
    with _read_transaction() as conn:
        job, investigation = agent_budget.load_execution(conn, job_id)
        agent_budget.require_running(job, investigation, expected_attempt)
        return _execution_view(job, investigation, expected_attempt)


def _validate_copy(model_type, value, code):
    try:
        if isinstance(value, model_type):
            value = value.model_dump(mode="json", by_alias=True)
        return model_type.model_validate(value)
    except (ValidationError, ValueError, TypeError) as exc:
        raise InvestigationError(code, "研判记录结构校验失败") from exc


def _json_copy(data, byte_limit):
    try:
        serialized = json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True)
        size = len(serialized.encode("utf-8"))
    except (ValueError, TypeError, RecursionError) as exc:
        raise InvestigationError("INVALID_INPUT", "执行记录必须是可序列化的业务数据") from exc
    if size > byte_limit:
        raise InvestigationError("STEP_LIMIT", "执行记录数据超过约定大小", 409)
    return json.loads(serialized)


def append_step(
    job_id: str, expected_attempt: int, *, role: AgentRole, kind: str, summary: str,
    details: dict | None = None,
) -> dict:
    """追加业务轨迹。details只接收调用方筛选的公开业务字段，不传提示或请求正文。"""
    if (role not in {"analyst", "verifier", "responder"}
            or not isinstance(kind, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", kind)
            or not isinstance(summary, str) or not summary.strip() or len(summary) > 1000
            or (details is not None and not isinstance(details, dict))):
        raise InvestigationError("INVALID_INPUT", "执行记录角色、类型、说明或详情不合法")
    details = _json_copy(details if details is not None else {}, 16384)
    with immediate_transaction() as conn:
        job, investigation = agent_budget.load_execution(conn, job_id)
        agent_budget.require_running(job, investigation, expected_attempt)
        steps = investigation["steps"]
        if len(steps) >= 64:
            raise InvestigationError("STEP_LIMIT", "执行记录数量达到上限", 409)
        entry = {
            "sequence": len(steps) + 1, "attempt": expected_attempt, "role": role,
            "kind": kind, "summary": summary, "details": details, "created_at": db.now(),
        }
        steps.append(entry)
        db.put(conn, db.investigations, investigation)
        return entry


def store_candidate(job_id: str, expected_attempt: int, candidate: CandidateResult) -> CandidateEnvelope:
    """验证并复制正文，由执行器生成候选ID/hash，保存于当前未完成尝试。"""
    copied = _validate_copy(CandidateResult, candidate, "MODEL_INVALID")
    payload = copied.model_dump(mode="json")
    envelope = CandidateEnvelope(candidate_id="IC" + uuid4().hex, candidate_hash=db.digest(payload), candidate=copied)
    record = envelope.model_dump(mode="json")
    with immediate_transaction() as conn:
        job, investigation = agent_budget.load_execution(conn, job_id)
        attempt = agent_budget.require_running(job, investigation, expected_attempt)
        agent_budget.ensure_budget_active(investigation)
        if copied.scenario != investigation["scenario"]:
            raise InvestigationError("INVALID_SCENARIO", "候选与任务场景不一致")
        candidates = attempt["candidates"]
        if candidates and (len(candidates) > 1 or investigation["budget"]["revision_attempt"] != expected_attempt):
            raise InvestigationError("STEP_LIMIT", "新候选需要已计数的修订额度", 409)
        candidates.append(record)
        db.put(conn, db.investigations, investigation)
    return envelope


def _verify_envelope(candidate):
    verified = _validate_copy(CandidateEnvelope, candidate, "INVALID_REF")
    supplied = verified.model_dump(mode="json")
    if supplied["candidate_hash"] != db.digest(supplied["candidate"]):
        raise InvestigationError("INVALID_REF", "候选正文与指纹不一致")
    return supplied


def _candidate_record(attempt, supplied):
    current = attempt["candidates"][-1] if attempt["candidates"] else None
    if (not current or supplied["candidate_id"] != current["candidate_id"]
            or supplied["candidate_hash"] != current["candidate_hash"]
            or current["candidate_hash"] != db.digest(current["candidate"])):
        raise InvestigationError("INVALID_REF", "候选ID、正文或指纹与当前尝试不一致")
    return current


def append_handoff(
    job_id: str, expected_attempt: int, packet: HandoffPacket, *,
    candidate: CandidateEnvelope | None = None,
) -> dict:
    """追加当前尝试的交接，可绑定最新候选；角色、阶段和引用真实性由B3核验。"""
    packet = _validate_copy(HandoffPacket, packet, "MODEL_INVALID")
    record = packet.model_dump(mode="json", by_alias=True)
    supplied = _verify_envelope(candidate) if candidate is not None else None
    with immediate_transaction() as conn:
        job, investigation = agent_budget.load_execution(conn, job_id)
        attempt = agent_budget.require_running(job, investigation, expected_attempt)
        agent_budget.ensure_budget_active(investigation)
        if packet.snapshot_hash != investigation["snapshot_hash"]:
            raise InvestigationError("INVALID_REF", "交接不属于本次冻结依据")
        handoffs = investigation["handoffs"]
        if len(handoffs) >= investigation["budget"]["limits"]["decisions"]:
            raise InvestigationError("STEP_LIMIT", "交接数量达到上限", 409)
        if any(item["packet"]["handoff_id"] == packet.handoff_id for item in handoffs):
            raise InvestigationError("REQUEST_CONFLICT", "已有相同交接标识", 409)
        if supplied is not None:
            current = _candidate_record(attempt, supplied)
            binding = {key: current[key] for key in ("candidate_id", "candidate_hash")}
        else:
            binding = {}
        entry = {"attempt": expected_attempt, "packet": record, "created_at": db.now(), **binding}
        handoffs.append(entry)
        db.put(conn, db.investigations, investigation)
        return entry


def _new_stop(code, message):
    if (not isinstance(code, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,99}", code)
            or not isinstance(message, str) or not message.strip() or len(message) > 1000):
        raise InvestigationError("INVALID_INPUT", "停止原因需要安全错误码及公开业务说明")
    return {"code": code, "message": message}


def _write_terminal(conn, job, investigation, attempt, *, status, stop):
    timestamp = db.now()
    attempt.update(finished_at=timestamp, stop_reason=stop)
    investigation["stop_reason"] = stop
    job.update(status=status, stage="finished", finished_at=timestamp)
    db.put(conn, db.investigations, investigation)
    db.put(conn, db.jobs, job)
    return _receipt(job, investigation)


def complete(
    job_id: str, expected_attempt: int, candidate: CandidateEnvelope, *,
    availability: Availability, stop_code: str = "COMPLETED", stop_message: str = "已形成研判结果",
) -> dict:
    """B3完成动作、证据及复核后调用。仅当前候选可与job成功终态一同落库。"""
    stop = _new_stop(stop_code, stop_message)
    if availability not in ("complete", "limited"):
        raise InvestigationError("INVALID_INPUT", "研判结果可用性不合法")
    supplied = _verify_envelope(candidate)
    with immediate_transaction() as conn:
        job, investigation = agent_budget.load_execution(conn, job_id)
        attempt = agent_budget.require_running(job, investigation, expected_attempt)
        agent_budget.ensure_budget_active(investigation)
        current = _candidate_record(attempt, supplied)
        if availability == "complete" and current["candidate"]["unknowns"]:
            raise InvestigationError("INVALID_INPUT", "含未知项的研判须标记为受限可用")
        if any(entry["status"] == "reserved" for entry in investigation["budget"]["requests"]):
            raise InvestigationError("INVESTIGATION_NOT_READY", "请求尚未结算或标记未知", 409)
        investigation.update(
            availability=availability, result=current["candidate"], result_hash=current["candidate_hash"],
        )
        job["result_ref"] = {"type": "investigation", "id": investigation["id"]}
        return _write_terminal(conn, job, investigation, attempt, status="succeeded", stop=stop)


def _fail_running(conn, job, investigation, attempt, stop):
    agent_budget.close_pending_requests(
        investigation, attempt["number"], code=stop["code"], timestamp=db.now(),
    )
    job.update(result_ref=None, error_code=stop["code"], error_message=stop["message"])
    return _write_terminal(conn, job, investigation, attempt, status="failed", stop=stop)


def fail(job_id: str, expected_attempt: int, *, code: str, message: str) -> dict:
    """只停止期望尝试，保留诊断和所有预留；说明须为可展示的业务文本。"""
    stop = _new_stop(code, message)
    with immediate_transaction() as conn:
        job, investigation = agent_budget.load_execution(conn, job_id)
        attempt = agent_budget.require_running(job, investigation, expected_attempt)
        return _fail_running(conn, job, investigation, attempt, investigation["budget"]["stop_reason"] or stop)


def recover_running() -> list[str]:
    """重启时将仍属于扫描时尝试的running研判标为失败，逐项提交。"""
    with _read_transaction() as conn:
        rows = db.all_rows(conn, db.jobs, status="running")
    recovered = []
    for prior in rows:
        if prior["kind"] != "investigate":
            continue
        with immediate_transaction() as conn:
            job, investigation = agent_budget.load_execution(conn, prior["id"])
            if job["status"] != "running" or job["attempt_count"] != prior["attempt_count"]:
                continue
            attempt = agent_budget.require_running(job, investigation, prior["attempt_count"])
            stop = _new_stop("WORKER_RESTARTED", "研判执行中断，可在额度允许时重试整项任务")
            _fail_running(conn, job, investigation, attempt, stop)
            recovered.append(job["id"])
    return recovered


def retry_failed(user: dict, job_id: str) -> dict:
    """本人仍有场景权限才可将失败任务重新入队，保留原快照及累计记录。"""
    _allow(user, {"analyst", "pr"})
    with immediate_transaction() as conn:
        job, investigation = agent_budget.load_execution(conn, job_id)
        _allow_creation(user, investigation["scenario"])
        if investigation["created_by"] != user["id"]:
            raise InvestigationError("FORBIDDEN", "只能重试本人发起的研判", 403)
        if job["status"] != "failed":
            raise InvestigationError("INVESTIGATION_NOT_READY", "仅可重试失败的研判", 409)
        agent_budget.check_retry_budget(investigation)
        job.update(status="queued", stage=None, started_at=None, finished_at=None, error_code=None, error_message=None)
        investigation["stop_reason"] = None
        db.put(conn, db.investigations, investigation)
        db.put(conn, db.jobs, job)
        return _receipt(job, investigation)
