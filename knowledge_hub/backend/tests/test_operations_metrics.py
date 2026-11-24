from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.models import AuditEvent, Conversation, QueryTurn, Task, User
from app.operations_metrics import dashboard


ASKED = datetime(2026, 11, 23, 16, 15, tzinfo=UTC)
SHANGHAI_DAY = ASKED.date() + timedelta(days=1)


def _turn(db, user_id, *, asked=ASKED, status="completed", usage=None, faq=False):
    conversation_id, task_id, attempt_id, turn_id = (str(uuid4()) for _ in range(4))
    db.add(Conversation(id=conversation_id, owner_id=user_id, title="合成提问"))
    db.add(Task(id=task_id, attempt_id=attempt_id, owner_id=user_id, owner_token_version=1,
                kind="query", queue="hub_query", idempotency_key=task_id, status=status,
                created_at=asked, updated_at=asked + timedelta(seconds=2)))
    db.flush()
    db.add(QueryTurn(id=turn_id, conversation_id=conversation_id, task_id=task_id,
                     attempt_id=attempt_id, question="合成问题", status=status,
                     retrieval_audit={"faq_id": "sample"} if faq else {}, usage=usage, created_at=asked))
    return turn_id, attempt_id


def _archive(db, turn_id, usage, *, attempt_id=None):
    db.add(AuditEvent(id=str(uuid4()), event_type="query.attempt_archived", object_id=turn_id,
                      created_at=ASKED + timedelta(days=2),
                      details={"attempt_id": attempt_id or str(uuid4()), "status": "failed", "usage": usage}))


def _generation(value):
    return {"input_tokens": value - 1, "output_tokens": 1, "total_tokens": value}


def test_dashboard_counts_retries_once_and_respects_date_and_department(setup):
    with setup[2]() as db:
        current = {"stages": {"answer": _generation(30), "rerank": {"total_tokens": 4}}}
        turn_id, attempt_id = _turn(db, "user-alice", usage=current)
        first = {"calls": [{"stage": "route", "usage": _generation(11)}],
                 "stages": {"route": _generation(1000)}}
        first_id = str(uuid4())
        _archive(db, turn_id, first, attempt_id=first_id)
        _archive(db, turn_id, first, attempt_id=first_id)
        _archive(db, turn_id, {"stages": {"route": _generation(13), "rerank": {"total_tokens": 2}}})
        _archive(db, turn_id, current, attempt_id=attempt_id)
        out_of_scope = {"stages": {"route": _generation(5000)}}
        _archive(db, _turn(db, "user-bob", usage=out_of_scope)[0], out_of_scope)
        _archive(db, _turn(db, "user-alice", asked=ASKED - timedelta(days=1), usage=out_of_scope)[0], out_of_scope)
        db.commit()
        result = dashboard(db, db.get(User, "user-alice"), (SHANGHAI_DAY, SHANGHAI_DAY))

    assert result["pv"] == result["uv"] == 1 and result["failed"] == 0
    assert result["latency"]["success"]["mean_ms"] == 2000
    assert result["token_trend"] == [{
        "date": SHANGHAI_DAY.isoformat(), "input_tokens": 51, "output_tokens": 3,
        "total_tokens": 54, "unknown_turns": 0, "rerank_total_tokens": 6, "rerank_unknown_turns": 0,
    }]


@pytest.mark.parametrize("status", ["completed", "running", "cancelled"])
def test_dashboard_keeps_archived_usage_and_counts_unknown_once(setup, status):
    with setup[2]() as db:
        turn_id, _ = _turn(db, "user-alice", status=status, faq=status == "completed")
        _archive(db, turn_id, {"stages": {"route": _generation(7), "rerank": {"total_tokens": 3}}})
        _archive(db, turn_id, {"stages": {"route": None, "rerank": None}})
        _archive(db, turn_id, {"calls": [{"stage": "route", "usage": None}, {"stage": "rerank", "usage": None}]})
        _archive(db, turn_id, None)
        _turn(db, "user-alice", usage={"calls": [], "stages": {}}, faq=True)
        db.commit()
        result = dashboard(db, db.get(User, "user-alice"), (SHANGHAI_DAY, SHANGHAI_DAY))

    assert result["token_trend"] == [{
        "date": SHANGHAI_DAY.isoformat(), "input_tokens": 6, "output_tokens": 1,
        "total_tokens": 7, "unknown_turns": 1, "rerank_total_tokens": 3, "rerank_unknown_turns": 1,
    }]
