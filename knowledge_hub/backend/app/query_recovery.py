"""用 PostgreSQL 连接锁识别中断的问答尝试，不依赖任务耗时猜测。"""
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import BigInteger, func, literal, select

from app.models import QueryTurn, Task


def _lock_key(attempt_id):
    return literal(UUID(attempt_id).int >> 65, type_=BigInteger)


def old_worker_active(db, attempt_id):
    return db.get_bind().dialect.name == "postgresql" and not db.scalar(
        select(func.pg_try_advisory_xact_lock(_lock_key(attempt_id)))
    )


@contextmanager
def query_attempt_lock(sessions, attempt_id):
    with sessions() as db:
        if db.get_bind().dialect.name != "postgresql":
            yield True  # 隔离测试的SQLite无会话锁。
            return
        conn = db.connection(execution_options={"isolation_level": "AUTOCOMMIT"})
        key = _lock_key(attempt_id)
        acquired = conn.scalar(select(func.pg_try_advisory_lock(key)))
        try:
            yield acquired
        finally:
            if acquired and not conn.invalidated:
                try:
                    conn.scalar(select(func.pg_advisory_unlock(key)))
                except Exception:
                    conn.invalidate()  # 不把可能持锁的连接还到池中。


def interrupt_running(db, task):
    turn = db.scalar(select(QueryTurn).where(QueryTurn.task_id == task.id))
    if task.status != "running" or not turn or turn.attempt_id != task.attempt_id:
        return False
    task.status = turn.status = "interrupted"
    task.error_code = "QUERY_INTERRUPTED"
    task.updated_at = datetime.now(timezone.utc)
    db.commit()
    return True


def recover_query(db, task):
    """只有成功获取该尝试的锁且仍在运行时，才可确认原 Worker 已失去连接。"""
    if task.status != "running" or db.get_bind().dialect.name != "postgresql":
        return
    attempt_id = task.attempt_id
    if old_worker_active(db, attempt_id):
        return
    db.refresh(task, with_for_update=True)
    if task.attempt_id == attempt_id:
        interrupt_running(db, task)
