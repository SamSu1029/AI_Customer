"""复用KB2.0的XADD/EXPIRE事务、游标读取和SSE事件格式。"""
import json
from datetime import datetime, timezone
from uuid import UUID

from pydantic import BaseModel

TERMINAL_EVENTS = {"task_completed", "task_failed", "task_cancelled"}


def stream_key(task_id: str, attempt_id: str) -> str:
    return f"hub:task:{UUID(task_id)}:{UUID(attempt_id)}:events"


class TaskEvent(BaseModel):
    event_id: str
    task_id: str
    attempt_id: str
    type: str
    timestamp: str
    data: dict

    def sse(self) -> str:
        payload = self.model_dump_json(exclude={"event_id", "type"})
        return f"id: {self.event_id}\nevent: {self.type}\ndata: {payload}\n\n"


def control_event(kind: str, data: dict) -> str:
    return f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


class TaskEventPublisher:
    def __init__(self, client, *, max_length: int, ttl_seconds: int):
        self.client, self.max_length, self.ttl_seconds = client, max_length, ttl_seconds

    def publish(self, task_id: str, attempt_id: str, kind: str, data: dict) -> str:
        key = stream_key(task_id, attempt_id)
        fields = {"task_id": task_id, "attempt_id": attempt_id, "type": kind,
                  "timestamp": datetime.now(timezone.utc).isoformat(),
                  "data": json.dumps(data, ensure_ascii=False, separators=(",", ":"))}
        with self.client.pipeline(transaction=True) as pipe:
            pipe.xadd(key, fields, maxlen=self.max_length, approximate=True)
            pipe.expire(key, self.ttl_seconds)
            event_id = pipe.execute()[0]
        return event_id.decode() if isinstance(event_id, bytes) else event_id


class TaskEventReader:
    def __init__(self, client):
        self.client = client

    async def read_after(self, task_id: str, attempt_id: str, cursor: str, block_ms: int):
        streams = await self.client.xread(
            {stream_key(task_id, attempt_id): cursor}, count=100, block=block_ms)
        return [TaskEvent(event_id=event_id, task_id=fields["task_id"],
                          attempt_id=fields["attempt_id"], type=fields["type"],
                          timestamp=fields["timestamp"], data=json.loads(fields["data"]))
                for _, entries in streams for event_id, fields in entries]

    async def first_event(self, task_id: str, attempt_id: str):
        entries = await self.client.xrange(stream_key(task_id, attempt_id), count=1)
        return entries[0] if entries else None
