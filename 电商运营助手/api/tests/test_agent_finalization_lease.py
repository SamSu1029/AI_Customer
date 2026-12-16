"""真实 service + 图 + SQL 事件记录，避免纯图替身掩盖收尾租约问题。"""
from contextlib import contextmanager

from langgraph.checkpoint.memory import InMemorySaver
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.agents.contracts import ReviewResumePayload, AgentDraftOutput
from app.models import AgentApproval, Workspace, WorkspaceMembership, AgentRun, AgentRunEvent, AgentRunStatus, Base, CreativePlan, Product, ProductDiagnosis, User, UserRole
from app.services import agent_runs, agent_leases, model_settings, agent_tasks, agent_workflows


@pytest.mark.parametrize("decision", ["approve", "reject", "edit_and_approve"])
def test_real_service_can_finish_graph_before_releasing_lease(monkeypatch, decision):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False)
    for module in (agent_runs, agent_leases, model_settings, agent_workflows):
        monkeypatch.setattr(module, "SessionLocal", sessions)
    with sessions() as db:
        user = User(email="test@example.com", display_name="test", role=UserRole.OWNER)
        workspace = Workspace(slug="final-test", name="测试空间")
        db.add_all([workspace, user])
        db.flush()
        db.add(WorkspaceMembership(workspace_id=workspace.id, user_id=user.id, role=UserRole.OWNER))
        product = Product(workspace_id=workspace.id, name="测试饼干", selling_points=["独立包装", "便携", "口感酥脆"])
        db.add_all([user, product])
        db.flush()
        run = agent_runs.create_agent_run_record(db, product=product, requested_by=user)
        db.commit()
        run_id, user_id = run.id, user.id

    saver = InMemorySaver()

    @contextmanager
    def checkpointer():
        yield saver

    agent_runs.run_agent_workflow(run_id, checkpointer_factory=checkpointer, lease_owner="first")
    with sessions() as db:
        run = db.get(AgentRun, run_id)
        assert run.status == AgentRunStatus.AWAITING_REVIEW
        approval = db.query(AgentApproval).filter_by(run_id=run_id).one()
        assert approval.request_payload["draft_output"] == run.draft_output
        assert approval.request_payload["draft_output"]["diagnosis"]
        assert approval.request_payload["quality_report"] == run.quality_report
        assert approval.request_payload["quality_report"]
        if decision == "edit_and_approve":
            output = AgentDraftOutput.model_validate(run.draft_output)
            output.creative_plans[0].title = "平台审批编辑后的标题"
            event = agent_tasks.decide_agent_approval(
                db, approval=approval, reviewer=db.get(User, user_id),
                reviewer_role=UserRole.OWNER, decision="approve", note=None,
                decision_payload={"edited_output": output.model_dump(mode="json")},
            )
            payload = ReviewResumePayload.model_validate(event.payload["resume_payload"])
            assert payload.decision == "edit_and_approve"
        else:
            payload = ReviewResumePayload(decision=decision)
            agent_runs.submit_agent_review(db, run=run, reviewer=db.get(User, user_id), payload=payload)
        db.commit()

    if decision == "edit_and_approve":
        # 恢复任务遇到瞬时异常后，下一次消息仍须能认领恢复状态。
        assert agent_runs._claim_agent_run(run_id, is_resume=True, lease_owner="transient")
        assert agent_workflows.mark_registered_workflow_error(
            run_id, RuntimeError("temporary failure"), will_retry=True,
            is_resume=True, lease_owner="transient",
        )
        with sessions() as db:
            assert db.get(AgentRun, run_id).status == AgentRunStatus.RESUME_QUEUED

    # 原实现会在 finalize 已完成后记录 agent_step_completed 时抛租约异常。
    agent_runs.run_agent_workflow(run_id, payload.model_dump(), checkpointer_factory=checkpointer, lease_owner="resumed")
    with sessions() as db:
        run = db.get(AgentRun, run_id)
        assert run.status == (AgentRunStatus.COMPLETED if decision != "reject" else AgentRunStatus.REJECTED)
        assert run.lease_owner is None and run.lease_expires_at is None
        assert db.query(AgentRunEvent).filter_by(run_id=run_id, event_type="agent_step_completed", operation_name="agent_output.persist").count() == 1
        assert db.query(ProductDiagnosis).count() == (1 if decision != "reject" else 0)
        assert db.query(CreativePlan).count() == (4 if decision != "reject" else 0)
        if decision == "edit_and_approve":
            assert db.query(CreativePlan).order_by(CreativePlan.id).first().title == "平台审批编辑后的标题"
        config = {"configurable": {"thread_id": run.thread_id}}
        checkpoint = saver.get_tuple(config)
        assert checkpoint.checkpoint["channel_values"]["final_status"] == ("completed" if decision != "reject" else "rejected")
    engine.dispose()
