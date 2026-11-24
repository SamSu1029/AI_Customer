"""移植KB2.0的Celery配置；队列、消息和事件均属于本项目。"""
from celery import Celery
from celery.schedules import crontab
from kombu import Exchange, Queue

from app.config import Settings


def create_celery_app(settings: Settings) -> Celery:
    app = Celery("knowledge_hub", broker=settings.broker_url())
    app.conf.update(
        task_serializer="json", accept_content=["json"], result_serializer="json",
        task_ignore_result=True, result_backend=None,
        task_acks_late=True, task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        broker_transport_options={
            "visibility_timeout": settings.broker_visibility_seconds,
            "global_keyprefix": "hub:",
        },
        broker_connection_retry_on_startup=True,
        broker_connection_timeout=5,
        task_publish_retry=False,
        task_default_queue="hub_ingestion",
        task_queues=tuple(Queue(name, Exchange(name), routing_key=name)
                          for name in ("hub_ingestion", "hub_query")),
        task_create_missing_queues=False,
        task_routes={
            "knowledge_hub.ingestion.*": {"queue": "hub_ingestion"},
            "knowledge_hub.query.*": {"queue": "hub_query"},
            "knowledge_hub.operations.*": {"queue": "hub_ingestion"},
        },
        imports=("app.tasks",),
        # 补投只处理PG中未确认投递的记录，消费端仍须原子抢占。
        beat_schedule={
            "redispatch-pending": {"task": "knowledge_hub.operations.redispatch", "schedule": 30.0},
            "analyze-faq-daily": {"task": "knowledge_hub.operations.schedule_faq", "schedule": crontab(hour=3, minute=0)},
        },
        worker_enable_remote_control=False,
        enable_utc=True, timezone="Asia/Shanghai",
    )
    # 本地导入用 threads(2)，问答用 solo。采用协作取消与外部请求超时。
    return app
