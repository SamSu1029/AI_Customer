"""公开状态和后端提示。检索细节保留在轮次内部审计。"""
from app.query_access import restricted_hit_current, revision_scope

NOTICES = {
    "answered": None,
    "partial_restricted": "部分参考资料因权限受限无法展示",
    "restricted": "检测到相关知识，但您当前无权访问",
    "no_evidence": "现有参考资料不足以回答该问题。",
    "indeterminate": "暂时无法核实是否有足够的参考资料，请稍后再试。",
    "technical_error": "问答暂时无法完成，请稍后重试。",
}
INCOMPLETE_NOTICE = "已根据核实的授权资料回答，暂时无法核实是否还有相关资料。"


def notice_for(state, has_answer=False):
    return INCOMPLETE_NOTICE if state == "indeterminate" and has_answer else NOTICES[state]


def decide_result(db, user, audit, has_answer):
    probe = audit["restricted_probe"]
    scope_changed = list(revision_scope(db, user)[1]) != probe["scope"]
    qualified = probe["qualified"]
    if (scope_changed or probe["state"] not in {"threshold_applied", "not_needed"}
            or any(not restricted_hit_current(db, user, hit) for hit in probe["hits"])):
        return "indeterminate"
    if not has_answer and audit["authorized_uncertain"]:
        return "indeterminate"
    if qualified:
        return "partial_restricted" if has_answer else "restricted"
    if audit["authorization_changed"]:
        return "indeterminate"
    return "answered" if has_answer else "no_evidence"


def agent_outcome(db, user, audit, has_answer):
    plan = audit["agent_plan"]
    if plan["clarification"]:
        return None, {"response_kind": "clarification", "coverage": None, "open_points": [],
                      "clarification": plan["clarification"]}
    searches = audit.get("agent_searches", [])
    unresolved, restricted, uncertain = [], False, plan["uncertain"]
    selected = set(plan["selected"])
    for point_id, text in plan["points"].items():
        point_calls = [row for row in searches if row["subquestion_id"] == point_id]
        states = [decide_result(db, user, row["facts"], bool(selected.intersection(row["references"])))
                  for row in point_calls]
        positive = any(state in {"restricted", "partial_restricted"} for state in states)
        restricted |= positive
        unknown = not states or "indeterminate" in states or any(row.get("limited") for row in point_calls)
        uncertain |= unknown
        if point_id not in plan["resolved"]:
            reason = "uncertain" if unknown or plan["uncertain"] else "restricted" if positive else (
                "no_evidence" if all(state == "no_evidence" for state in states) else "uncertain")
            unresolved.append({"text": text, "reason": reason})
    if uncertain:
        state = "indeterminate"
    elif restricted:
        state = "partial_restricted" if has_answer else "restricted"
    else:
        state = "answered" if has_answer else "no_evidence"
    coverage = ("partial" if unresolved or uncertain else "complete") if has_answer else "none"
    return state, {"response_kind": "answer" if has_answer else "notice", "coverage": coverage,
                   "open_points": unresolved, "clarification": None}


def public_result(db, user, turn, complete):
    empty = {"response_kind": None, "coverage": None, "open_points": [], "clarification": None}
    if turn.status == "failed":
        return "technical_error", NOTICES["technical_error"], {**empty, "response_kind": "notice"}
    if not complete:
        return None, None, empty
    audit = turn.retrieval_audit
    if "agent_plan" in audit:
        state, public = agent_outcome(db, user, audit, bool(turn.answer))
        return state, notice_for(state, bool(turn.answer)) if state else None, public
    state = audit.get("result_state", "answered" if turn.answer else "indeterminate")
    if state in {"partial_restricted", "restricted"}:
        qualified = audit.get("restricted_probe", {}).get("qualified", [])
        if not qualified or not any(restricted_hit_current(db, user, hit) for hit in qualified):
            state = "indeterminate"
    return state, notice_for(state, bool(turn.answer)), {
        **empty, "response_kind": "answer" if turn.answer else "notice",
        "coverage": "complete" if audit.get("faq_id") and turn.answer else None,
    }
