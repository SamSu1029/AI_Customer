import time
from uuid import uuid4

import fakeredis
from celery.contrib.testing.worker import start_worker
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.celery_app import create_celery_app
from app.config import Settings
from app.models import Base, Task
from app.seed import seed
from app.task_events import TaskEventPublisher, stream_key
from app.task_service import dispatch


def test_real_celery_solo_consumes_two_routes(tmp_path, monkeypatch):
    from app import tasks
    engine = create_engine(f"sqlite:///{tmp_path / 'worker.db'}", connect_args={"check_same_thread": False},
                           execution_options={"schema_translate_map": {"hub_v1": None}})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    redis = fakeredis.FakeRedis(decode_responses=True)
    publisher = TaskEventPublisher(redis, max_length=100, ttl_seconds=60)
    monkeypatch.setattr(tasks, "resources", lambda: (sessions, publisher))
    with sessions() as db:
        seed(db, "Test-only-password-123")
        records = [Task(id=str(uuid4()), attempt_id=str(uuid4()), owner_id="user-admin",
                        owner_token_version=1, kind="runtime_check", queue=queue, idempotency_key=queue)
                   for queue in ("hub_ingestion", "hub_query")]
        db.add_all(records)
        db.commit()
    settings = Settings(_env_file=None, database_url="sqlite://", jwt_secret="test-only-not-a-live-secret-0123456789",
                        redis_url="redis://localhost:6379/15")
    app = create_celery_app(settings)
    assert app.conf.broker_transport_options["global_keyprefix"] == "hub:"
    # 本测试使用内存Broker及Redis替身，不冒充VM Redis联调。
    app.conf.update(broker_url="memory://", broker_transport_options={})
    try:
        with start_worker(app, pool="solo", concurrency=1, queues=["hub_ingestion", "hub_query"],
                          perform_ping_check=False, shutdown_timeout=10):
            for task in records:
                assert dispatch(sessions, app, task.id)
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                with sessions() as db:
                    statuses = list(db.scalars(select(Task.status)))
                if statuses == ["completed", "completed"]:
                    break
                time.sleep(0.05)
            assert statuses == ["completed", "completed"]
            for task in records:
                assert redis.xlen(stream_key(task.id, task.attempt_id)) == 2
    finally:
        app.close()
        engine.dispose()
