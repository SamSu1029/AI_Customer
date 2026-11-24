import asyncio
import hashlib
import importlib.util
import io
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import fakeredis
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from kombu.exceptions import OperationalError
from pydantic import SecretStr
from sqlalchemy import create_engine, inspect, select, func, text

from app import query_service
from app.models import (Base, Conversation, QueryTurn, TurnEvidence, Task, User, Role,
                        KnowledgeUnit, Revision, Chunk, UnitGrant)
from app.query_access import effective_revisions, recent_history
from app.task_api import event_stream
from app.task_events import TaskEventPublisher, TaskEventReader
from app.task_service import dispatch_pending


class Sender:
    def __init__(self):
        self.messages = []
        self.fail = False

    def send_task(self, name, **kwargs):
        if self.fail:
            raise OperationalError("unavailable")
        self.messages.append((name, kwargs))


@pytest.fixture
def query_runtime(setup, monkeypatch):
    client, settings, sessions = setup
    client.app.state.settings = settings.model_copy(update={"redis_url": SecretStr("redis://localhost:6379/15")})
    sender = client.app.state.task_sender = Sender()
    monkeypatch.setattr(query_service, "query_available", lambda _settings: True)
    monkeypatch.setattr(query_service, "DEFAULT_QUERY_MODE", "basic")
    return client, sessions, sender


def conversation(client, header):
    response = client.post("/api/v1/conversations", headers=header, json={"title": "合成验收会话"})
    assert response.status_code == 201, response.text
    return response.json()["conversation_id"]


def submit(client, header, conversation_id, key=None, question="合成测试问题"):
    response = client.post(f"/api/v1/conversations/{conversation_id}/turns", headers=header,
                           json={"question": question, "idempotency_key": key or uuid4().hex})
    assert response.status_code == 202, response.text
    return response.json()


def knowledge(sessions, *, kind="global", subject=None):
    unit_id, revision_id, chunk_id = (str(uuid4()) for _ in range(3))
    content = "仅用于本地测试的证据 " + chunk_id
    with sessions() as db:
        db.add(KnowledgeUnit(id=unit_id, category_id="default", owner_id="user-curator",
                            title="合成资料", active_revision_id=revision_id))
        db.flush()
        db.add(Revision(id=revision_id, unit_id=unit_id, source_id=revision_id,
                        original_object_key="private-storage-key", filename="test.md", file_title="合成资料",
                        file_sha256="0"*64, status="ready"))
        db.flush()
        db.add(Chunk(id=chunk_id, revision_id=revision_id, chunk_index=0, title_path=["测试"],
                     content=content, content_hash=hashlib.sha256(content.encode()).hexdigest()))
        if kind:
            db.add(UnitGrant(id=str(uuid4()), unit_id=unit_id, kind=kind,
                             **({kind + "_id": subject} if kind != "global" else {})))
        db.commit()
    return unit_id, revision_id, chunk_id


def finish(sessions, task, chunks, histories=()):
    assert query_service.claim_query(sessions, task["task_id"], task["attempt_id"])
    query_service.save_basis(sessions, task["task_id"], task["attempt_id"], chunks, histories)
    query_service.complete_query(sessions, task["task_id"], task["attempt_id"], answer="合成答案[1]",
                                 citations=[{"citation_id": 1, "chunk_id": chunks[0], "url": "secret-url"}])


def test_production_unavailable_creates_no_turn_or_task(setup, login):
    client, settings, sessions = setup
    client.app.state.settings = settings.model_copy(update={"chat_model": "", "redis_url": None})
    client.app.state.task_sender = Sender()
    header = login("alice")
    cid = conversation(client, header)
    response = client.post(f"/api/v1/conversations/{cid}/turns", headers=header,
                           json={"question": "问题", "idempotency_key": "unavailable"})
    assert response.status_code == 503 and "暂未开放" in response.text
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(QueryTurn)) == 0
        assert db.scalar(select(func.count()).select_from(Task)) == 0


def test_owner_isolation_and_function_permission(query_runtime, login):
    client, sessions, _ = query_runtime
    alice, bob, admin = login("alice"), login("bob"), login("admin")
    cid = conversation(client, alice)
    task = submit(client, alice, cid)
    for other in (bob, admin):
        assert client.get("/api/v1/conversations", headers=other).json() == {"items": [], "next_cursor": None}
        assert client.get(f"/api/v1/conversations/{cid}", headers=other).status_code == 404
        assert client.post(f"/api/v1/conversations/{cid}/turns", headers=other,
                           json={"question": "x", "idempotency_key": "x"}).status_code == 404
        for suffix in ("", "/events"):
            assert client.get(f'/api/v1/tasks/{task["task_id"]}{suffix}', headers=other).status_code == 404
        assert client.post(f'/api/v1/turns/{task["turn_id"]}/cancel', headers=other).status_code == 404
    assert client.get(f"/api/v1/conversations/{cid}").status_code == 401
    with sessions() as db:
        db.get(Role, "role-user").permission_codes = []
        db.commit()
    assert client.get(f'/api/v1/tasks/{task["task_id"]}', headers=alice).status_code == 403
    assert client.get(f"/api/v1/conversations/{cid}", headers=alice).status_code == 403


def test_conversation_list_pages_by_timestamp_and_id(query_runtime, login):
    client, sessions, _ = query_runtime
    alice = login("alice")
    url = "/api/v1/conversations"
    tied_at = datetime(2025, 1, 2, tzinfo=timezone.utc)
    tied_ids = sorted((str(uuid4()) for _ in range(20)), reverse=True)
    newest, oldest = str(uuid4()), str(uuid4())
    rows = [(row_id, tied_at) for row_id in tied_ids]
    rows.extend([(newest, tied_at + timedelta(days=1)), (oldest, tied_at - timedelta(days=1))])
    with sessions() as db:
        db.add_all(Conversation(id=row_id, title="我的会话", owner_id="user-alice", created_at=created_at)
                   for row_id, created_at in rows)
        db.add(Conversation(id=str(uuid4()), title="其他人的会话", owner_id="user-bob", created_at=tied_at))
        db.commit()

    first = client.get(url, headers=alice).json()
    assert [row["conversation_id"] for row in first["items"]] == [newest, *tied_ids[:19]]
    assert first["next_cursor"]
    second = client.get(url, headers=alice, params={"before": first["next_cursor"]}).json()
    assert [row["conversation_id"] for row in second["items"]] == [tied_ids[-1], oldest]
    assert second["next_cursor"] is None
    for params, status in (({"before": "not-a-cursor"}, 400), ({"before": ""}, 422),
                           ({"limit": 0}, 422), ({"limit": 101}, 422)):
        assert client.get(url, headers=alice, params=params).status_code == status


def test_conversation_history_pages_in_order_and_rechecks_older_turns(query_runtime, login):
    client, sessions, _ = query_runtime
    alice, bob = login("alice"), login("bob")
    cid = conversation(client, alice)
    url = f"/api/v1/conversations/{cid}"
    submitted = [submit(client, alice, cid) for _ in range(5)]
    oldest, *tied, newest = [task["turn_id"] for task in submitted]
    tied.sort()
    older_unit, _, older_chunk = knowledge(sessions, kind="user", subject="user-alice")
    _, _, current_chunk = knowledge(sessions)
    tied_at = datetime(2025, 1, 2, tzinfo=timezone.utc)
    ordered = [oldest, *tied, newest]
    with sessions() as db:
        for turn_id, days in zip(ordered, (-1, 0, 0, 0, 1), strict=True):
            db.get(QueryTurn, turn_id).created_at = tied_at + timedelta(days=days)
        db.commit()

    finish(sessions, submitted[0], [older_chunk])
    finish(sessions, submitted[-1], [current_chunk])

    first = client.get(url, headers=alice, params={"limit": 2}).json()
    assert first["conversation_id"] == cid and first["title"] and first["created_at"]
    assert [turn["turn_id"] for turn in first["turns"]] == [tied[-1], newest]
    latest = first["turns"][-1]
    assert latest["answer"] == "合成答案[1]" and latest["citations"][0]["chunk_id"] == current_chunk
    assert latest["images"] == [] and latest["asked_at"] and latest["answered_at"]
    older_params = {"limit": 2, "before": first["next_cursor"]}
    assert client.get(url, headers=bob, params=older_params).status_code == 404
    second = client.get(url, headers=alice, params=older_params).json()
    assert [turn["turn_id"] for turn in second["turns"]] == tied[:2]
    oldest_params = {"limit": 2, "before": second["next_cursor"]}
    assert client.get(url, headers=alice, params=oldest_params).json()["turns"][0]["answer"]

    with sessions() as db:
        grant = db.scalar(select(UnitGrant).where(UnitGrant.unit_id == older_unit))
        db.delete(grant)
        db.commit()
    third = client.get(url, headers=alice, params=oldest_params).json()
    assert third["next_cursor"] is None and [turn["turn_id"] for turn in third["turns"]] == [oldest]
    revoked = third["turns"][0]
    assert revoked["access_revoked"] and revoked["answer"] is None and revoked["citations"] == revoked["images"] == []


def test_duplicate_conflicts_and_broker_retry(query_runtime, login):
    client, sessions, sender = query_runtime
    header = login("alice")
    cid = conversation(client, header)
    sender.fail = True
    task = submit(client, header, cid, key="duplicate")
    assert task["status"] == "queued" and not task["dispatched"]
    sender.fail = False
    assert submit(client, header, cid, key="duplicate")["turn_id"] == task["turn_id"]
    assert len(sender.messages) == 1
    assert sender.messages[0] == ("knowledge_hub.query.execute", {
        "args": [task["task_id"], task["attempt_id"]], "queue": "hub_query", "task_id": task["attempt_id"]})
    assert dispatch_pending(sessions, sender) == 0
    for target, question in ((cid, "changed"), (conversation(client, header), "合成测试问题")):
        assert client.post(f"/api/v1/conversations/{target}/turns", headers=header,
                           json={"question": question, "idempotency_key": "duplicate"}).status_code == 409
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(QueryTurn)) == 1
        assert db.scalar(select(func.count()).select_from(Task)) == 1


@pytest.mark.parametrize("kind,subject,username,allowed", [
    (None, None, "alice", False), (None, None, "admin", True),
    (None, None, "curator", False), ("global", None, "alice", True),
    ("department", "dept-sales", "alice", True), ("department", "dept-root", "alice", False),
    ("role", "role-manager", "carol", True), ("role", "role-manager", "alice", False),
    ("user", "user-alice", "alice", True), ("user", "user-alice", "bob", False),
])
def test_current_scope_matrix(query_runtime, kind, subject, username, allowed):
    _, sessions, _ = query_runtime
    unit, rev, _ = knowledge(sessions, kind=kind, subject=subject)
    with sessions() as db:
        user = db.get(User, "user-" + username)
        assert (rev in effective_revisions(db, user)) is allowed
        db.get(KnowledgeUnit, unit).enabled = False
        db.commit()
        assert rev not in effective_revisions(db, user)  # 管理员也不能读取失效版本。


def test_or_and_admin_revocation(query_runtime):
    _, sessions, _ = query_runtime
    unit, rev, _ = knowledge(sessions, kind="department", subject="dept-hr")
    with sessions() as db:
        db.add(UnitGrant(id=str(uuid4()), unit_id=unit, kind="user", user_id="user-alice"))
        db.commit()
        assert rev in effective_revisions(db, db.get(User, "user-alice"))
        admin = db.get(User, "user-admin")
        admin.roles = [db.get(Role, "role-user")]
        db.commit()
        assert rev not in effective_revisions(db, admin)


def test_draft_revision_and_unready_content_never_authorized(query_runtime):
    _, sessions, _ = query_runtime
    unit, rev, _ = knowledge(sessions)
    with sessions() as db:
        admin = db.get(User, "user-admin")
        db.get(KnowledgeUnit, unit).active_revision_id = None
        db.commit()
        assert effective_revisions(db, admin) == []
        db.get(KnowledgeUnit, unit).active_revision_id = rev
        db.get(Revision, rev).status = "failed"
        db.commit()
        assert effective_revisions(db, admin) == []


def test_unauthorized_basis_rolls_back_and_disabled_worker_fails(query_runtime, login):
    client, sessions, _ = query_runtime
    header = login("alice")
    task = submit(client, header, conversation(client, header))
    evidence = knowledge(sessions, kind=None)
    assert query_service.claim_query(sessions, task["task_id"], task["attempt_id"])
    with pytest.raises(HTTPException):
        query_service.save_basis(sessions, task["task_id"], task["attempt_id"], [evidence[2]])
    with sessions() as db:
        assert not db.get(QueryTurn, task["turn_id"]).evidence_ready
        assert db.scalar(select(func.count()).select_from(TurnEvidence)) == 0
    pending = submit(client, header, conversation(client, header))
    with sessions() as db:
        db.get(User, "user-alice").enabled = False
        db.commit()
    class Publisher:
        def publish(self, *args): pass
    query_service.execute_query(sessions, Publisher(), pending["task_id"], pending["attempt_id"])
    with sessions() as db:
        assert db.get(Task, pending["task_id"]).error_code == "AUTHORIZATION_CHANGED"
        assert db.get(QueryTurn, pending["turn_id"]).status == "failed"


@pytest.mark.parametrize("change", ["revoke", "disable", "delete", "switch", "hash"])
def test_all_basis_controls_history_snapshot_replay_and_sources(query_runtime, login, change):
    client, sessions, _ = query_runtime
    header = login("alice")
    cid = conversation(client, header)
    first, hidden = knowledge(sessions), knowledge(sessions)
    task = submit(client, header, cid)
    finish(sessions, task, [first[2], hidden[2]])  # 第二份依据未在答案中引用。
    url = f'/api/v1/turns/{task["turn_id"]}/sources/{first[2]}'
    assert client.get(url, headers=header).status_code == 200
    before = client.get(f"/api/v1/conversations/{cid}", headers=header).json()["turns"][0]
    assert before["answer"] and before["usage"] is None
    assert "secret-url" not in str(before) and "private-storage-key" not in str(before)
    with sessions() as db:
        turn = db.get(QueryTurn, task["turn_id"])
        turn.retrieval_audit = {"blocked": ["internal-only"]}
        db.get(Task, task["task_id"]).result = {"answer": "unsafe-task-result", "audit": "internal-only"}
        unit = db.get(KnowledgeUnit, hidden[0])
        if change == "revoke":
            for grant in db.scalars(select(UnitGrant).where(UnitGrant.unit_id == unit.id)):
                db.delete(grant)
        elif change == "disable": unit.enabled = False
        elif change == "delete": unit.deleted = True
        elif change == "switch": unit.active_revision_id = first[1]
        else: db.get(Chunk, hidden[2]).content = "tampered"
        db.commit()
    after = client.get(f"/api/v1/conversations/{cid}", headers=header).json()["turns"][0]
    assert after["answer"] is None and after["citations"] == [] and after["access_revoked"]
    snapshot = client.get(f'/api/v1/tasks/{task["task_id"]}', headers=header)
    assert snapshot.json()["result"] == {"answer": None, "citations": [], "images": []}
    assert "internal-only" not in snapshot.text and "unsafe-task-result" not in snapshot.text
    assert client.get(url, headers=header).status_code == 404
    with sessions() as db:
        assert recent_history(db, db.get(User, "user-alice"), cid) == []
    assert "access_revoked" in stream_once(client, header, task, [("task_started", {}), ("answer_delta", {"delta": "secret"})])


def test_history_dependencies_are_transitive_and_frozen(query_runtime, login):
    client, sessions, _ = query_runtime
    header = login("alice")
    cid = conversation(client, header)
    old, new = knowledge(sessions), knowledge(sessions)
    prior = submit(client, header, cid)
    finish(sessions, prior, [old[2]])
    current = submit(client, header, cid)
    finish(sessions, current, [new[2]], [prior["turn_id"]])
    with sessions() as db:
        evidence = list(db.scalars(select(TurnEvidence).where(TurnEvidence.turn_id == current["turn_id"])))
        assert {(e.chunk_id, e.origin) for e in evidence} == {(old[2], "history"), (new[2], "retrieval")}
        assert len(recent_history(db, db.get(User, "user-alice"), cid)) == 2
        db.get(KnowledgeUnit, old[0]).enabled = False
        db.commit()
    rows = client.get(f"/api/v1/conversations/{cid}", headers=header).json()["turns"]
    assert all(row["answer"] is None for row in rows)


@pytest.mark.parametrize("running", [False, True])
def test_cancel_updates_turn_and_prevents_completion(query_runtime, login, running):
    client, sessions, _ = query_runtime
    header = login("alice")
    task = submit(client, header, conversation(client, header))
    if running:
        assert query_service.claim_query(sessions, task["task_id"], task["attempt_id"])
        query_service.save_basis(sessions, task["task_id"], task["attempt_id"], [])
    endpoint = f'/api/v1/tasks/{task["task_id"]}/cancel' if running else f'/api/v1/turns/{task["turn_id"]}/cancel'
    assert client.post(endpoint, headers=header).json()["status"] == "cancelled"
    assert not query_service.claim_query(sessions, task["task_id"], task["attempt_id"])
    with pytest.raises(HTTPException):
        query_service.complete_query(sessions, task["task_id"], task["attempt_id"], answer="must not complete", citations=[])
    with sessions() as db:
        assert db.get(QueryTurn, task["turn_id"]).status == db.get(Task, task["task_id"]).status == "cancelled"
    assert client.post(f'/api/v1/tasks/{task["task_id"]}/retry', headers=header).status_code == 409


def test_completion_requires_basis_and_does_not_lose_completed_on_cancel(query_runtime, login):
    client, sessions, _ = query_runtime
    header = login("alice")
    task = submit(client, header, conversation(client, header))
    assert query_service.claim_query(sessions, task["task_id"], task["attempt_id"])
    with pytest.raises(HTTPException):
        query_service.complete_query(sessions, task["task_id"], task["attempt_id"], answer="x", citations=[])
    query_service.save_basis(sessions, task["task_id"], task["attempt_id"], [])
    with pytest.raises(HTTPException):
        query_service.save_basis(sessions, task["task_id"], task["attempt_id"], [])
    query_service.complete_query(sessions, task["task_id"], task["attempt_id"], answer="明确无依据", citations=[])
    assert client.post(f'/api/v1/turns/{task["turn_id"]}/cancel', headers=header).json()["status"] == "completed"


def test_worker_unavailable_and_repeated_delivery(query_runtime, login, monkeypatch):
    client, sessions, _ = query_runtime
    header = login("alice")
    task = submit(client, header, conversation(client, header))
    monkeypatch.setattr(query_service, "query_available", lambda _settings: False)
    class Publisher:
        events = []
        def publish(self, *args): self.events.append(args)
    publisher = Publisher()
    query_service.execute_query(sessions, publisher, task["task_id"], task["attempt_id"])
    query_service.execute_query(sessions, publisher, task["task_id"], task["attempt_id"])
    snapshot = client.get(f'/api/v1/tasks/{task["task_id"]}', headers=header).json()
    assert snapshot["status"] == "failed" and snapshot["error_code"] == "QUERY_NOT_CONFIGURED"
    assert len(publisher.events) == 2 and publisher.events[-1][2] == "task_failed"
    with sessions() as db:
        assert db.get(QueryTurn, task["turn_id"]).status == "failed"


def stream_once(client, header, task, events):
    server = fakeredis.FakeServer()
    redis = fakeredis.FakeRedis(server=server, decode_responses=True)
    publisher = TaskEventPublisher(redis, max_length=100, ttl_seconds=60)
    for kind, data in events:
        publisher.publish(task["task_id"], task["attempt_id"], kind, data)
    class Request:
        app = client.app
        async def is_disconnected(self): return False
    async def read():
        reader_client = fakeredis.FakeAsyncRedis(server=server, decode_responses=True)
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=header["Authorization"][7:])
        stream = event_stream(Request(), task["task_id"], task["attempt_id"], "0-0", credentials,
                              TaskEventReader(reader_client))
        try:
            return await anext(stream)
        finally:
            await stream.aclose()
            await reader_client.aclose()
    try:
        return asyncio.run(read())
    finally:
        redis.close()


def test_expired_stream_uses_safe_pg_snapshot(query_runtime, login):
    client, sessions, _ = query_runtime
    header = login("alice")
    task = submit(client, header, conversation(client, header))
    evidence = knowledge(sessions)
    finish(sessions, task, [evidence[2]])
    message = stream_once(client, header, task, [])
    assert "task_snapshot" in message and "合成答案" in message and "private-storage-key" not in message


def test_replay_rechecks_sources_between_events(query_runtime, login):
    client, sessions, _ = query_runtime
    header = login("alice")
    task = submit(client, header, conversation(client, header))
    evidence = knowledge(sessions)
    finish(sessions, task, [evidence[2]])
    server = fakeredis.FakeServer()
    redis = fakeredis.FakeRedis(server=server, decode_responses=True)
    publisher = TaskEventPublisher(redis, max_length=100, ttl_seconds=60)
    publisher.publish(task["task_id"], task["attempt_id"], "task_started", {"audit": "must-not-leak"})
    publisher.publish(task["task_id"], task["attempt_id"], "answer_delta", {"delta": "must-not-leak"})
    class Request:
        app = client.app
        async def is_disconnected(self): return False
    async def scenario():
        reader_client = fakeredis.FakeAsyncRedis(server=server, decode_responses=True)
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=header["Authorization"][7:])
        stream = event_stream(Request(), task["task_id"], task["attempt_id"], "0-0", credentials,
                              TaskEventReader(reader_client))
        try:
            first = await anext(stream)
            assert "task_started" in first and "must-not-leak" not in first
            with sessions() as db:
                db.get(KnowledgeUnit, evidence[0]).enabled = False
                db.commit()
            second = await anext(stream)
            assert "access_revoked" in second and "must-not-leak" not in second
        finally:
            await stream.aclose()
            await reader_client.aclose()
    asyncio.run(scenario())
    redis.close()


def test_query_migration_is_additive_scoped_and_reversible():
    path = Path(__file__).resolve().parents[1] / "migrations_v1/versions/3a91c27d0e54_query_foundation.py"
    spec = importlib.util.spec_from_file_location("query_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert migration.down_revision == "23e42b1f43fb"
    output = io.StringIO()
    with Operations.context(MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})):
        migration.upgrade()
    ddl = output.getvalue()
    assert "public." not in ddl and "ALTER TABLE" not in ddl and "DROP " not in ddl
    assert "REFERENCES hub_v1.chunks" in ddl and "REFERENCES hub_v1.revisions" in ddl
    engine = create_engine("sqlite://")
    tables = {"conversations", "query_turns", "turn_evidence"}
    with engine.begin() as connection:
        connection.execute(text("ATTACH DATABASE ':memory:' AS hub_v1"))
        connection.execute(text("CREATE TABLE legacy_marker(value TEXT)"))
        connection.execute(text("INSERT INTO legacy_marker VALUES ('unchanged')"))
        Base.metadata.create_all(connection, tables=[t for t in Base.metadata.sorted_tables if t.name not in tables])
        before = set(inspect(connection).get_table_names(schema="hub_v1"))
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            for name in tables:
                actual = inspect(connection).get_columns(name, schema="hub_v1")
                expected = Base.metadata.tables["hub_v1." + name]
                assert {c["name"]: c["nullable"] for c in actual} == {c.name: c.nullable for c in expected.columns}
            migration.downgrade()
        assert set(inspect(connection).get_table_names(schema="hub_v1")) == before
        assert connection.scalar(text("SELECT value FROM legacy_marker")) == "unchanged"
    engine.dispose()
