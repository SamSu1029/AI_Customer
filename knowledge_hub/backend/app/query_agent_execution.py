"""执行问答 Agent 并沿用现有轮次提交和事件边界。"""
from time import monotonic

from app.query_service import authorize_attempt, complete_query, save_basis
from app.workflows.query.agent_flow import prepare_agent, plan_record, stream_agent_answer, summarize_agent_usage
from app.workflows.query.agent_tools import AgentTools


def execute_agent(sessions, settings, task_id, attempt_id, budget, delta, phase, start=None):
    start = monotonic() if start is None else start
    phase("routing")
    tools = AgentTools(sessions, settings, task_id, attempt_id, budget=budget, phase=phase)
    prepared = prepare_agent(sessions, settings, task_id, attempt_id, tools=tools)
    with sessions() as db:
        _, turn, _ = authorize_attempt(db, task_id, attempt_id)
        turn.rewritten_query = prepared.answer_state["rewritten_query"]
        db.commit()
    save_basis(sessions, task_id, attempt_id, [], usage=summarize_agent_usage(budget.calls))
    if not prepared.clarification and prepared.answer_state["reranked_chunks"]:
        phase("generating")
    answer, citations = stream_agent_answer(prepared, settings, delta)
    complete_query(sessions, task_id, attempt_id, answer=answer, citations=citations,
                   usage=summarize_agent_usage(budget.calls), duration_ms=round((monotonic() - start) * 1000),
                   agent_plan=plan_record(prepared))
