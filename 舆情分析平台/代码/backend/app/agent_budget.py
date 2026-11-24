"""研判账本。远端调用方必须在预留事务提交后发送同一份请求字节。"""
import re
from contextlib import contextmanager
from typing import Literal
from uuid import uuid4

from . import db


INPUT_MARGIN = 4000
OVERAGE = "模型实际用量超过预留，已停止后续执行"
Counter = Literal["decisions", "tools", "revisions"]


class InvestigationError(Exception):
    def __init__(self, code: str, message: str, http_status: int = 422):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


@contextmanager
def immediate_transaction():
    """持有本次短写事务。禁止跨网络调用或工具计算持有连接。"""
    with db.engine.connect() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


def load_execution(conn, job_id):
    """使用调用方连接读取本次研判和关联job，不负责启停事务。"""
    job = db.get(conn, db.jobs, job_id)
    if not job or job["kind"] != "investigate":
        raise InvestigationError("NOT_FOUND", "研判任务不存在", 404)
    investigation = db.get(conn, db.investigations, job["payload"]["investigation_id"])
    if not investigation or investigation["job_id"] != job_id:
        raise InvestigationError("NOT_FOUND", "研判记录不存在", 404)
    return job, investigation


def require_running(job, investigation, expected_attempt: int):
    attempts = investigation["attempts"]
    if (job["status"] != "running" or not attempts
            or attempts[-1]["number"] != expected_attempt
            or job["attempt_count"] != expected_attempt):
        raise InvestigationError("INVESTIGATION_NOT_READY", "当前研判尝试已变更或结束", 409)
    return attempts[-1]


def new_budget(model_config: dict) -> dict:
    try:
        config_limits = {
            name: int(min(cap, model_config[key]))
            for name, cap, key in (
                ("requests", 10, "max_calls"),
                ("input_tokens", 80000, "max_input_tokens"),
                ("output_tokens", 20000, "max_output_tokens"),
            )
        }
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise InvestigationError("INVALID_SETTINGS", "研判预算配置不完整") from exc
    if min(config_limits.values()) < 1:
        raise InvestigationError("INVALID_SETTINGS", "研判预算配置必须为正数")
    return {
        "limits": {**config_limits, "decisions": 16, "tools": 10, "revisions": 1, "attempts": 2},
        "counts": {"decisions": 0, "tools": 0, "revisions": 0},
        "revision_attempt": None,
        "requests": [],
        "stop_reason": None,
    }


def budget_progress(investigation: dict) -> dict:
    """从账本副本计算用量、剩余额度和用量已知性，供展示及调用前检查。"""
    budget = investigation["budget"]
    requests = budget["requests"]
    used = {
        **budget["counts"],
        "requests": len(requests),
        "attempts": len(investigation["attempts"]),
        "input_tokens": 0,
        "output_tokens": 0,
    }
    for request in requests:
        charged = request["usage"] if request["status"] == "settled" else request["reserved"]
        used["input_tokens"] += charged["input_tokens"]
        used["output_tokens"] += charged["output_tokens"]
    return {
        "used": used,
        "remaining": {name: max(limit - used[name], 0) for name, limit in budget["limits"].items()},
        "usage_known": all(request["usage_known"] for request in requests),
        "stop_reason": dict(budget["stop_reason"]) if budget["stop_reason"] else None,
    }


def ensure_budget_active(investigation):
    stop = investigation["budget"]["stop_reason"]
    if stop:
        raise InvestigationError(stop["code"], stop["message"], 409)


def check_retry_budget(investigation):
    ensure_budget_active(investigation)
    remaining = budget_progress(investigation)["remaining"]
    if not remaining["attempts"]:
        raise InvestigationError("ATTEMPT_LIMIT", "研判已达到尝试次数上限", 409)
    if not remaining["decisions"]:
        raise InvestigationError("STEP_LIMIT", "研判决策步数已用尽", 409)
    if investigation["agent_mode"] == "live" and (
        not remaining["requests"] or not remaining["output_tokens"]
        or remaining["input_tokens"] <= INPUT_MARGIN
    ):
        raise InvestigationError("BUDGET_EXCEEDED", "研判远端调用额度不足", 409)


def consume(job_id: str, expected_attempt: int, counter: Counter) -> int:
    """原子消耗一次决策、工具执行或内容修订，返回该项累计次数。"""
    with immediate_transaction() as conn:
        job, investigation = load_execution(conn, job_id)
        require_running(job, investigation, expected_attempt)
        ensure_budget_active(investigation)
        budget = investigation["budget"]
        if counter not in budget["counts"]:
            raise InvestigationError("INVALID_INPUT", "不支持的研判计数类型")
        count = budget["counts"][counter]
        if count >= budget["limits"][counter]:
            raise InvestigationError("STEP_LIMIT", "研判决策、工具或修订次数已达到上限", 409)
        budget["counts"][counter] = count + 1
        if counter == "revisions":
            budget["revision_attempt"] = expected_attempt
        db.put(conn, db.investigations, investigation)
        return count + 1


def reserve_request(
    job_id: str, expected_attempt: int, *, model: str, request_bytes: bytes,
    max_tokens: int, prompt_version: str, tools_version: str, schema_version: str,
) -> dict:
    """提交预留后返回账本条目，调用方用 request_id 结算。只保存元数据。"""
    versions = {"prompt": prompt_version, "tools": tools_version, "schema": schema_version}
    if (not isinstance(request_bytes, bytes) or not request_bytes
            or type(max_tokens) is not int or max_tokens < 1
            or any(not isinstance(value, str) or not value.strip() or len(value) > 200
                   for value in (model, *versions.values()))):
        raise InvestigationError("INVALID_INPUT", "缺少完整请求字节、模型、输出上限或版本标识")
    reserved = {"input_tokens": len(request_bytes) + INPUT_MARGIN, "output_tokens": max_tokens}
    with immediate_transaction() as conn:
        job, investigation = load_execution(conn, job_id)
        require_running(job, investigation, expected_attempt)
        ensure_budget_active(investigation)
        if investigation["agent_mode"] != "live":
            raise InvestigationError("INVALID_INPUT", "回放研判不能预留远端调用")
        requests = investigation["budget"]["requests"]
        if any(entry["status"] == "reserved" for entry in requests):
            raise InvestigationError("INVESTIGATION_NOT_READY", "前一次请求仍待结算", 409)
        remaining = budget_progress(investigation)["remaining"]
        if not remaining["requests"] or any(amount > remaining[key] for key, amount in reserved.items()):
            raise InvestigationError("BUDGET_EXCEEDED", "研判远端调用额度不足", 409)
        entry = {
            "request_id": "IR" + uuid4().hex, "attempt": expected_attempt, "model": model,
            "versions": versions, "reserved": reserved, "usage": None,
            "usage_known": False, "status": "reserved", "reserved_at": db.now(),
        }
        requests.append(entry)
        db.put(conn, db.investigations, investigation)
        return entry


def _mark_unknown(entry, code, timestamp):
    entry.update(status="unknown", usage_known=False, closed_at=timestamp, unknown_reason=code)


def close_pending_requests(investigation, attempt, *, code, timestamp):
    for entry in investigation["budget"]["requests"]:
        if entry["attempt"] == attempt and entry["status"] == "reserved":
            _mark_unknown(entry, code, timestamp)


def settle_request(
    job_id: str, expected_attempt: int, request_id: str, *,
    input_tokens: int | None = None, output_tokens: int | None = None,
    unknown_reason: str = "USAGE_UNAVAILABLE",
) -> dict:
    """完整usage一次结算，缺失或无效特定值时以unknown结束并保留预留。"""
    usage = None
    if all(type(value) is int and value >= 0 for value in (input_tokens, output_tokens)):
        usage = {"input_tokens": input_tokens, "output_tokens": output_tokens}
    if not isinstance(unknown_reason, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,99}", unknown_reason):
        raise InvestigationError("INVALID_INPUT", "未知用量原因必须为安全错误码")
    with immediate_transaction() as conn:
        job, investigation = load_execution(conn, job_id)
        require_running(job, investigation, expected_attempt)
        budget = investigation["budget"]
        entry = next(
            (item for item in budget["requests"]
             if item["request_id"] == request_id and item["attempt"] == expected_attempt),
            None,
        )
        if entry is None:
            raise InvestigationError("INVALID_REF", "请求标识不属于本次研判尝试")
        timestamp = db.now()
        if entry["status"] != "reserved":
            if entry["usage"] == usage:
                return entry
            # 先提交第一次冲突记录，再向调用方报错，避免回滚诊断。
            if "settlement_conflict" not in entry:
                entry["settlement_conflict"] = {"reported_usage": usage, "at": timestamp}
                db.put(conn, db.investigations, investigation)
        else:
            if usage is None:
                _mark_unknown(entry, unknown_reason, timestamp)
            else:
                overage = any(amount > entry["reserved"][key] for key, amount in usage.items())
                entry.update(status="settled", usage=usage, usage_known=True, closed_at=timestamp, overage=overage)
                if overage:
                    budget["stop_reason"] = {"code": "BUDGET_EXCEEDED", "message": OVERAGE}
            db.put(conn, db.investigations, investigation)
            return entry
    raise InvestigationError("REQUEST_CONFLICT", "同一调用不能以不同用量重复结算", 409)
