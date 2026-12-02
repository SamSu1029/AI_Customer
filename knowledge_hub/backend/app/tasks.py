from functools import lru_cache

from celery import shared_task
from redis import Redis

from app.config import get_settings
from app.database import make_sessions
from app.task_events import TaskEventPublisher
from app.task_service import dispatch, dispatch_pending, execute_runtime_check


@lru_cache
def resources():
    settings = get_settings()
    sessions = make_sessions(settings)
    redis = Redis.from_url(settings.broker_url(), decode_responses=True,
                           socket_connect_timeout=5, socket_timeout=5)
    publisher = TaskEventPublisher(redis, max_length=settings.event_max_length,
                                   ttl_seconds=settings.event_ttl_seconds)
    return sessions, publisher


@shared_task(name="knowledge_hub.ingestion.execute", ignore_result=True)
def ingestion_execute(task_id: str, attempt_id: str):
    sessions, publisher = resources()
    from app.models import Task
    with sessions() as db:
        task = db.get(Task, task_id)
        kind = task.kind if task else None
    if kind == "knowledge_import":
        from app.ingestion_service import execute_import
        execute_import(sessions, publisher, task_id, attempt_id)
    else:
        execute_runtime_check(sessions, publisher, task_id, attempt_id, "hub_ingestion")


@shared_task(name="knowledge_hub.query.execute", ignore_result=True)
def query_execute(task_id: str, attempt_id: str):
    sessions, publisher = resources()
    from app.models import Task
    with sessions() as db:
        task = db.get(Task, task_id)
        kind = task.kind if task else None
    if kind == "query":
        from app.query_service import execute_query
        execute_query(sessions, publisher, task_id, attempt_id)
    else:
        execute_runtime_check(sessions, publisher, task_id, attempt_id, "hub_query")


@shared_task(name="knowledge_hub.query.retrieve", ignore_result=True)
def retrieval_execute(payload: dict):
    from app.retrieval_service import execute_retrieval
    sessions, _ = resources()
    settings = get_settings()
    with Redis.from_url(settings.broker_url(), decode_responses=True,
                        socket_connect_timeout=2, socket_timeout=2) as redis:
        execute_retrieval(sessions, settings, redis, payload)


@shared_task(bind=True, name="knowledge_hub.operations.redispatch", ignore_result=True)
def redispatch(self):
    sessions, _ = resources()
    dispatch_pending(sessions, self.app)


@shared_task(name="knowledge_hub.operations.execute", ignore_result=True)
def operations_execute(task_id: str, attempt_id: str):
    from app.operations_worker import execute_operations

    sessions, publisher = resources()
    execute_operations(sessions, publisher, task_id, attempt_id)


@shared_task(bind=True, name="knowledge_hub.operations.schedule_faq", ignore_result=True)
def schedule_faq(self):
    from app.operations_worker import schedule_faq_analysis

    sessions, _ = resources()
    with sessions() as db:
        task = schedule_faq_analysis(db)
    if task is not None:
        dispatch(sessions, self.app, task.id)
