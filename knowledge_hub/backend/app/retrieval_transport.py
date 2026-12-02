"""短期 RPC 结果，不创建问答业务任务；沿用 hub_query 队列和模型缓存。"""
import json
from time import monotonic, sleep, time

from redis import Redis
from redis.exceptions import RedisError
from kombu.exceptions import OperationalError

from app.celery_app import create_celery_app
from app.retrieval_service import failure

WAIT_SECONDS = 60


def keys(request_id):
    return f"hub:retrieval:{request_id}:live", f"hub:retrieval:{request_id}:result"


def exchange(settings, payload):
    redis = sender = None
    live_key, result_key = keys(payload["request_id"])
    end = monotonic() + WAIT_SECONDS
    payload = {**payload, "deadline": time() + WAIT_SECONDS}
    try:
        redis = Redis.from_url(settings.broker_url(), decode_responses=True,
                               socket_connect_timeout=2, socket_timeout=2)
        redis.set(live_key, "1", ex=WAIT_SECONDS + 5)
        sender = create_celery_app(settings)
        sender.send_task("knowledge_hub.query.retrieve", args=[payload], queue="hub_query",
                         expires=WAIT_SECONDS, task_id=payload["request_id"])
        while monotonic() < end:
            raw = redis.get(result_key)
            if raw is not None:
                return json.loads(raw)
            sleep(0.1)
        raise failure("RETRIEVAL_TIMEOUT", 504, "检索超时，请稍后重试")
    except (RedisError, OperationalError, OSError, ValueError):
        raise failure("DEPENDENCY_UNAVAILABLE", 503, "检索队列暂时不可用") from None
    finally:
        if redis is not None:
            try:
                redis.delete(live_key, result_key)
            except RedisError:
                pass
            redis.close()
        if sender is not None:
            sender.close()
