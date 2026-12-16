"""整合边界：只用内存数据库、Celery 发布替身和模型替身。"""

from datetime import UTC, datetime, timedelta
import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session, sessionmaker

from app.api.routes import model_settings
from app.core.config import Settings
from app.models import Base, OutboxEvent, OutboxEventStatus
from app.services import outbox
from app.worker import tasks
from app.worker.celery_app import celery_app


@pytest.fixture
def outbox_db(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(outbox, "SessionLocal", sessions)
    yield sessions
    engine.dispose()


def add_event(db, *, key, due_at, attempts=0):
    event = OutboxEvent(
        aggregate_type="agent_run",
        aggregate_id="42",
        event_type="workflow.run.requested",
        payload={"run_id": 42, "resume_payload": None},
        idempotency_key=key,
        status=OutboxEventStatus.PENDING,
        available_at=due_at,
        attempts=attempts,
    )
    db.add(event)
    db.commit()
    return event.id


def test_beat_task_dispatches_due_events_once_across_repeated_scans(outbox_db, monkeypatch):
    sent = []
    monkeypatch.setattr(tasks.run_registered_agent_workflow_task, "apply_async", lambda **kw: sent.append(kw))
    now = datetime.now(UTC)
    with outbox_db() as db:
        due_id = add_event(db, key="due", due_at=now - timedelta(seconds=1))
        future_id = add_event(db, key="future", due_at=now + timedelta(hours=1))

    # 通过 Beat 配置中的真实注册任务执行，覆盖配置 -> wrapper -> service。
    entry = celery_app.conf.beat_schedule["dispatch-agent-outbox"]
    task = celery_app.tasks[entry["task"]]
    assert task.run() == 1
    assert task.run() == 0
    assert sent == [{"args": [42, None], "queue": "agent.workflow"}]
    with outbox_db() as db:
        assert db.get(OutboxEvent, due_id).status == OutboxEventStatus.PUBLISHED
        assert db.get(OutboxEvent, future_id).status == OutboxEventStatus.PENDING


@pytest.mark.parametrize("attempts,expected", [(0, OutboxEventStatus.PENDING), (9, OutboxEventStatus.FAILED)])
def test_outbox_publish_failure_records_retry_or_terminal_failure(outbox_db, monkeypatch, attempts, expected):
    def unavailable(**kwargs):
        raise RuntimeError("broker unavailable")

    monkeypatch.setattr(tasks.run_registered_agent_workflow_task, "apply_async", unavailable)
    with outbox_db() as db:
        event_id = add_event(db, key="retry", due_at=datetime.now(UTC), attempts=attempts)
    assert outbox.dispatch_pending_outbox_events() == 0
    with outbox_db() as db:
        event = db.get(OutboxEvent, event_id)
        assert event.status == expected
        assert event.attempts == attempts + 1
        assert event.published_at is None
        assert event.error == "broker unavailable"
        if expected == OutboxEventStatus.PENDING:
            assert event.available_at.replace(tzinfo=UTC) > datetime.now(UTC)


def test_kick_only_enqueues_a_scan_and_beat_targets_registered_maintenance_tasks(monkeypatch):
    sent = []
    monkeypatch.setattr(tasks.dispatch_outbox_events_task, "apply_async", lambda **kw: sent.append(kw))
    outbox.kick_outbox_dispatcher()
    assert sent == [{"queue": "maintenance"}]
    schedules = celery_app.conf.beat_schedule
    assert schedules["dispatch-agent-outbox"]["schedule"] == 5.0
    entry = schedules["maintain-agent-runtime"]
    assert entry["schedule"] == 30.0
    monkeypatch.setattr(tasks, "maintain_agent_runtime", lambda: {"recovered": 1})
    assert celery_app.tasks[entry["task"]].run() == {"recovered": 1}


@pytest.mark.parametrize("target", ["image", "video"])
def test_media_test_endpoint_uses_preserved_independent_provider_settings(monkeypatch, target):
    from app.services import image_generation_qwen, video_generation_qwen

    settings = Settings(
        _env_file=None,
        DATABASE_URL="sqlite://",
        IMAGE_PROVIDER="dashscope",
        VIDEO_PROVIDER="dashscope",
        LLM_BASE_URL="https://workspace.example/compatible-mode/v1",
        LLM_API_KEY="fake-test-key",
        QWEN_IMAGE_MODEL="qwen-image-3.0",
        WAN_VIDEO_MODEL="wan3.0-video-prime",
    )
    monkeypatch.setattr(model_settings, "get_runtime_settings", lambda: settings)
    captured = []

    def image_submit(prompt, size, resolved):
        captured.append(resolved.qwen_image_model)
        return "fake-image-task"

    def video_submit(prompt, resolved, **kwargs):
        captured.append(resolved.wan_video_model)
        return "fake-video-task"

    monkeypatch.setattr(image_generation_qwen, "_create_qwen_image_task", image_submit)
    monkeypatch.setattr(video_generation_qwen, "create_wan_video_task", video_submit)
    result = getattr(model_settings, f"_test_{target}_model")()
    assert result["ok"] is True
    assert captured == ["qwen-image-3.0" if target == "image" else "wan3.0-video-prime"]
    assert f"fake-{target}-task" in result["message"]


def test_local_migration_history_matches_integrated_model_columns():
    """完整迁移只应用于内存 SQLite，不读取或修改课程数据库。"""
    migration_root = Path(__file__).resolve().parents[1] / "alembic"
    config = Config()
    config.set_main_option("script_location", str(migration_root))
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_heads() == ["c20261209a01"]
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            last_module = None
            for revision in reversed(list(scripts.walk_revisions())):
                spec = importlib.util.spec_from_file_location(revision.revision, revision.path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                module.upgrade()
                last_module = module
            inspector = inspect(connection)
            assert set(inspector.get_table_names()) == set(Base.metadata.tables)
            for name, table in Base.metadata.tables.items():
                assert {c["name"] for c in inspector.get_columns(name)} == set(table.columns.keys()), name
            last_module.downgrade()
            assert "last_snapshot_id" not in {c["name"] for c in inspect(connection).get_columns("competitor_monitors")}
            last_module.upgrade()
    engine.dispose()
