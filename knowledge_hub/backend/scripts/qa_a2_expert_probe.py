"""One synthetic protocol call; never reads business data or records model text."""
from contextlib import nullcontext
import json
from pathlib import Path
from types import SimpleNamespace

from app.config import Settings
from app.errors import ExternalServiceError
from app.workflows.query import agent_flow
from app.workflows.query.agent_budget import AgentBudget


def main():
    settings = Settings()
    assert settings.chat_model == "qwen-flash", "Configured probe model differs; no call made"
    safe = {"issue": "QA-A2-01", "expert_round": 1, "synthetic_only": True,
            "database_read": False, "model_calls": 0, "output_budget": 600,
            "hypothesis": "Action-specific required schemas expose constraints missing from the former flat Decision schema."}
    model = agent_flow.create_chat_model(settings)

    class Proxy:
        def bind_tools(self, *args, **kwargs):
            bound = model.bind_tools(*args, **kwargs)

            def invoke(*args, **kwargs):
                safe["model_calls"] += 1
                raw = bound.invoke(*args, **kwargs)
                safe["protocol"] = agent_flow._protocol_diagnostic(raw, agent_flow.DECISION_ACTIONS)
                safe["usage"] = raw.usage_metadata
                return raw

            return SimpleNamespace(invoke=invoke)

    agent_flow.create_chat_model = lambda _: Proxy()
    tools = SimpleNamespace(settings=settings, sessions=nullcontext, check=lambda _: None,
                            phase=lambda _: None, budget=AgentBudget())
    payload = {
        "question": "虚构云岚项目住宿限额、交单期限和所需凭据分别是什么？",
        "points": {"q1": "住宿限额", "q2": "交单期限", "q3": "所需凭据"},
        "searched_points": ["q1"], "tools_remaining": 3,
        "steps": [{"action": "search_knowledge", "status": "ok", "points": ["q1"], "query": "云岚住宿限额"}],
        "documents": [{"reference": "a" * 64, "title": "虚构云岚住宿规定", "section": ["限额"],
                       "text": "云岚项目住宿每晚限额123元。交单时限及凭据要求见《云岚报销细则》。"}],
        "references_by_point": {"q1": ["a" * 64], "q2": [], "q3": []},
    }
    try:
        result = agent_flow.structured_action(tools, agent_flow.Decision, "decision",
            agent_flow.DECISION_PROMPT, payload, action_schemas=agent_flow.DECISION_ACTIONS)
        safe.update(parsed=True, action=result.action,
                    registered_point=result.subquestion_id in payload["points"],
                    nonempty_search_question=bool(result.question.strip()),
                    observation_driven_query="报销细则" in result.question)
    except ExternalServiceError as error:
        safe.update(parsed=False, error_code=error.code, diagnostics=error.details)
    path = Path(__file__).resolve().parents[2] / "evidence/stage4/qa-a2-expert-r1-synthetic-auto-protocol.json"
    path.write_text(json.dumps(safe, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(safe, ensure_ascii=False))


if __name__ == "__main__":
    main()
