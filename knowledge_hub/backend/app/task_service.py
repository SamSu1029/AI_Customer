from datetime import datetime, timezone
import logging

from kombu.exceptions import OperationalError
from redis.exceptions import RedisError
from sqlalchemy import select, update

from app.auth import is_system_admin
from app.ingestion_recovery import IMPORT_ACTOR_KEY, WORKER_RESULT_KEY
from app.models import Task, User

log = logging.getLogger(__name__)
TERMINAL = {"completed", "failed", "cancelled", "interrupted"}
OPERATIONS_KINDS = {"operations_faq_analysis", "operations_gap_retest", "operations_gap_diagnosis"}


def task_data(task: Task) -> dict:
    result = task.result
    if task.kind == "knowledge_import":
        result = {key: value for key, value in result.items()
                  if key not in {WORKER_RESULT_KEY, IMPORT_ACTOR_KEY}}
    elif task.kind == "operations_gap_diagnosis":
        result = {"gap_id": result.get("gap_id")}
    return {"task_id": task.id, "attempt_id": task.attempt_id, "kind": task.kind,
            "status": task.status, "dispatched": task.dispatched,
            "result": result, "error_code": task.error_code,
            "phase": task.phase, "revision_id": task.revision_id}


def dispatch(sessions, sender, task_id: str) -> bool:
    with sessions() as db:
        task = db.get(Task, task_id)
        if not task or task.status != "queued" or task.dispatched:
            return False
        attempt_id, queue, kind = task.attempt_id, task.queue, task.kind
    if kind in OPERATIONS_KINDS:
        name = "knowledge_hub.operations.execute"
    else:
        name = "knowledge_hub.query.execute" if queue == "hub_query" else "knowledge_hub.ingestion.execute"
    try:
        sender.send_task(name, args=[task_id, attempt_id], queue=queue, task_id=attempt_id)
    except (OperationalError, RedisError, OSError):
        # 不确定是否发出时仍保留待投递；消费者按PG状态防重入。
        log.warning("task dispatch pending task_id=%s", task_id)
        return False
    with sessions() as db:
        db.execute(update(Task).where(Task.id == task_id, Task.attempt_id == attempt_id)
                   .values(dispatched=True))
        db.commit()
    return True


def dispatch_pending(sessions, sender):
    with sessions() as db:
        ids = list(db.scalars(select(Task.id).where(
            Task.status == "queued", Task.dispatched.is_(False)).limit(100)))
    return sum(dispatch(sessions, sender, task_id) for task_id in ids)


def execute_runtime_check(sessions, publisher, task_id: str, attempt_id: str, queue: str):
    """真实队列接线检查；只操作自己的任务，不伪造导入或问答结果。"""
    with sessions() as db:
        claimed = db.execute(update(Task).where(
            Task.id == task_id, Task.attempt_id == attempt_id, Task.queue == queue,
            Task.status == "queued").values(status="running", updated_at=datetime.now(timezone.utc)))
        if claimed.rowcount != 1:
            return
        db.commit()

    def emit(kind, data):
        try:
            publisher.publish(task_id, attempt_id, kind, data)
        except (RedisError, OSError):
            # PG的结果不因通知失败被回滚；SSE可回查终态。
            log.warning("task event unavailable task_id=%s", task_id)

    emit("task_started", {"queue": queue})
    with sessions() as db:
        task = db.scalar(select(Task).where(Task.id == task_id).with_for_update())
        user = db.get(User, task.owner_id)
        if task.cancel_requested or task.status == "cancelled":
            task.status = "cancelled"
        elif (not user or not user.enabled or user.token_version != task.owner_token_version
              or not is_system_admin(user)):
            task.status, task.error_code = "failed", "AUTHORIZATION_CHANGED"
        elif task.kind != "runtime_check":
            task.status, task.error_code = "failed", "UNSUPPORTED_TASK_KIND"
        else:
            task.status, task.result = "completed", {"queue": queue}
        task.updated_at = datetime.now(timezone.utc)
        db.commit()
        payload = task_data(task)
    event = {"completed": "task_completed", "cancelled": "task_cancelled"}.get(payload["status"], "task_failed")
    emit(event, payload)
