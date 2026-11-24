"""按本机进程身份确认导入执行者已退出。"""
from datetime import datetime, timezone
from socket import gethostname

import psutil

from app.ingestion_progress import finish_stage
from app.models import Revision


WORKER_RESULT_KEY = "_import_worker"
IMPORT_ACTOR_KEY = "_import_actor"


def worker_identity(attempt_id):
    process = psutil.Process()
    return {
        "attempt_id": attempt_id,
        "host": gethostname().casefold(),
        "pid": process.pid,
        "started_at": process.create_time(),
    }


def worker_has_exited(identity, attempt_id):
    if not isinstance(identity, dict) or identity.get("attempt_id") != attempt_id:
        return False
    pid, started_at = identity.get("pid"), identity.get("started_at")
    if (identity.get("host") != gethostname().casefold()
            or type(pid) is not int or pid <= 0
            or type(started_at) not in (int, float) or not started_at > 0):
        return False
    try:
        # PID 重用时，新进程的启动时间与原执行者不同。
        return psutil.Process(pid).create_time() != started_at
    except psutil.ZombieProcess:
        return True
    except psutil.NoSuchProcess:
        return True
    except (psutil.Error, OSError, OverflowError):
        return False


def _is_unfinished(task):
    return task.kind == "knowledge_import" and (
        task.status == "running"
        or (task.status == "cancelled" and task.cancel_requested and task.phase != "cancelled")
    )


def recover_import(db, task):
    """只在原执行者退出后更新原尝试。事务由调用方提交。"""
    if not _is_unfinished(task):
        return False
    attempt_id = task.attempt_id
    identity = task.result.get(WORKER_RESULT_KEY)
    if not worker_has_exited(identity, attempt_id):
        return False
    db.refresh(task, with_for_update=True)
    if (task.attempt_id != attempt_id or not _is_unfinished(task)
            or task.result.get(WORKER_RESULT_KEY) != identity):
        return False
    revision = db.get(Revision, task.revision_id)
    if revision is None or revision.status == "ready":
        return False

    if task.cancel_requested:
        task.status, task.phase, task.error_code = "cancelled", "cancelled", None
    else:
        task.status, task.error_code = "interrupted", "IMPORT_WORKER_EXITED"
        task.result = {**task.result, "error_message": "导入进程已退出，请检查后重试"}
    revision.status = task.status
    task.updated_at = datetime.now(timezone.utc)
    finish_stage(task, task.status, task.updated_at)
    return True
