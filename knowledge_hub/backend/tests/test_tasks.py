import asyncio
from uuid import uuid4

import fakeredis
import pytest
from fastapi.security import HTTPAuthorizationCredentials
from kombu.exceptions import OperationalError
from pydantic import SecretStr
from redis.exceptions import ConnectionError

from app.models import Task, User
from app.task_api import event_stream
from app.task_events import TaskEventPublisher, TaskEventReader, stream_key
from app.task_service import dispatch_pending, execute_runtime_check


class Sender:
    def __init__(self):
        self.messages = []
        self.fail = False

    def send_task(self, name, **kwargs):
        if self.fail:
            raise OperationalError("broker unavailable")
        self.messages.append((name, kwargs))


@pytest.fixture
def runtime(setup):
    client, settings, sessions = setup
    client.app.state.settings = settings.model_copy(update={"redis_url": SecretStr("redis://localhost:6379/15")})
    sender = client.app.state.task_sender = Sender()
    server = fakeredis.FakeServer()
    redis = fakeredis.FakeRedis(server=server, decode_responses=True)
    publisher = TaskEventPublisher(redis, max_length=100, ttl_seconds=60)
    return client, sessions, sender, redis, publisher, server


def submit(runtime, header, queue="hub_ingestion", key=None):
    response = runtime[0].post("/api/v1/admin/runtime-checks", headers=header,
                              json={"queue": queue, "idempotency_key": key or uuid4().hex})
    assert response.status_code == 202, response.text
    return response.json()


def test_dispatch_failure_is_durable_and_retried(runtime, login):
    client, sessions, sender, *_ = runtime
    sender.fail = True
    task = submit(runtime, login("admin"))
    assert task["status"] == "queued" and not task["dispatched"]
    sender.fail = False
    assert dispatch_pending(sessions, sender) == 1
    assert dispatch_pending(sessions, sender) == 0
    assert sender.messages[0][1]["args"] == [task["task_id"], task["attempt_id"]]


def test_idempotency_and_worker_claim_prevent_duplicate_execution(runtime, login):
    client, sessions, sender, redis, publisher, _ = runtime
    admin = login("admin")
    task = submit(runtime, admin, key="same-request")
    assert submit(runtime, admin, key="same-request")["task_id"] == task["task_id"]
    assert len(sender.messages) == 1
    assert client.post("/api/v1/admin/runtime-checks", headers=admin,
                       json={"queue": "hub_query", "idempotency_key": "same-request"}).status_code == 409
    execute_runtime_check(sessions, publisher, task["task_id"], task["attempt_id"], "hub_query")
    assert redis.dbsize() == 0  # 错误队列不可抢占任务。
    execute_runtime_check(sessions, publisher, task["task_id"], task["attempt_id"], "hub_ingestion")
    execute_runtime_check(sessions, publisher, task["task_id"], task["attempt_id"], "hub_ingestion")
    key = stream_key(task["task_id"], task["attempt_id"])
    assert redis.xlen(key) == 2 and 0 < redis.ttl(key) <= 60
    assert client.get(f'/api/v1/tasks/{task["task_id"]}', headers=admin).json()["status"] == "completed"


def test_task_access_cancel_and_current_worker_authorization(runtime, login):
    client, sessions, _, _, publisher, _ = runtime
    admin, alice = login("admin"), login("alice")
    assert client.post("/api/v1/admin/runtime-checks", headers=alice,
                       json={"queue": "hub_query", "idempotency_key": "bad"}).status_code == 403
    task = submit(runtime, admin)
    url = f'/api/v1/tasks/{task["task_id"]}'
    assert client.get(url, headers=alice).status_code == 404
    assert client.get(url + "/events", headers=alice).status_code == 404
    assert client.post(url + "/cancel", headers=admin).json()["status"] == "cancelled"
    execute_runtime_check(sessions, publisher, task["task_id"], task["attempt_id"], "hub_ingestion")
    assert client.get(url, headers=admin).json()["status"] == "cancelled"
    task = submit(runtime, admin)
    assert client.post("/api/v1/auth/logout", headers=admin).status_code == 200
    execute_runtime_check(sessions, publisher, task["task_id"], task["attempt_id"], "hub_ingestion")
    with sessions() as db:
        assert db.get(Task, task["task_id"]).error_code == "AUTHORIZATION_CHANGED"
    assert client.get("/api/v1/auth/me", headers=admin).status_code == 401


def test_pg_completion_survives_event_outage(runtime, login):
    task = submit(runtime, login("admin"))
    class BrokenPublisher:
        def publish(self, *_):
            raise ConnectionError("unavailable")
    execute_runtime_check(runtime[1], BrokenPublisher(), task["task_id"], task["attempt_id"], "hub_ingestion")
    with runtime[1]() as db:
        assert db.get(Task, task["task_id"]).status == "completed"


class StreamRequest:
    def __init__(self, app):
        self.app = app
    async def is_disconnected(self):
        return False


def test_sse_replay_rechecks_revoked_identity(runtime, login):
    client, sessions, _, _, publisher, server = runtime
    header = login("admin")
    task = submit(runtime, header)
    execute_runtime_check(sessions, publisher, task["task_id"], task["attempt_id"], "hub_ingestion")
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=header["Authorization"][7:])

    async def scenario():
        redis = fakeredis.FakeAsyncRedis(server=server, decode_responses=True)
        stream = event_stream(StreamRequest(client.app), task["task_id"], task["attempt_id"],
                              "0-0", credentials, TaskEventReader(redis))
        assert "task_started" in await anext(stream)
        with sessions() as db:
            user = db.get(User, "user-admin")
            user.roles = []
            db.commit()
        message = await anext(stream)
        assert "access_revoked" in message and "hub_ingestion" not in message
        await stream.aclose()
        await redis.aclose()
    asyncio.run(scenario())


def test_stream_expiry_and_trim_require_snapshot(runtime, login):
    client, sessions, _, redis, publisher, server = runtime
    header = login("admin")
    task = submit(runtime, header)
    execute_runtime_check(sessions, publisher, task["task_id"], task["attempt_id"], "hub_ingestion")
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=header["Authorization"][7:])
    key = stream_key(task["task_id"], task["attempt_id"])
    redis.xtrim(key, maxlen=1, approximate=False)

    async def read_one():
        connection = fakeredis.FakeAsyncRedis(server=server, decode_responses=True)
        stream = event_stream(StreamRequest(client.app), task["task_id"], task["attempt_id"],
                              "0-0", credentials, TaskEventReader(connection))
        message = await anext(stream)
        await stream.aclose()
        await connection.aclose()
        return message
    assert "resync_required" in asyncio.run(read_one())
    redis.delete(key)
    assert "task_snapshot" in asyncio.run(read_one())


def test_system_admin_inheritance_cannot_be_obtained_by_role_name(client, login, setup):
    from app.auth import PERMISSIONS
    admin = login("admin")
    assert set(client.get("/api/v1/auth/me", headers=admin).json()["permissions"]) == set(PERMISSIONS)
    response = client.post("/api/v1/roles", headers=admin,
                           json={"name": "伪装管理员", "permission_codes": ["admin.organization"], "code": "system_admin"})
    assert response.status_code == 422
    curator = client.get("/api/v1/auth/me", headers=login("curator")).json()
    assert "knowledge.manage_all" in curator["permissions"]
    assert "admin.organization" not in curator["permissions"]
