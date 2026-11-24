"""验证本项目真实PG、Redis、两条Worker队列和SSE；不操作旧项目。"""
import json
import time
from pathlib import Path
from uuid import uuid4
import httpx
from sqlalchemy import inspect, text
from app.config import Settings
from app.database import make_engine

settings=Settings()
results=[]
with httpx.Client(base_url="http://127.0.0.1:18500", trust_env=False, timeout=15) as client:
    response=client.post("/api/v1/auth/login",json={"username":"admin","password":settings.demo_password.get_secret_value()})
    response.raise_for_status()
    client.headers["Authorization"]="Bearer "+response.json()["access_token"]
    for queue in ("hub_ingestion","hub_query"):
        response=client.post("/api/v1/admin/runtime-checks",json={"queue":queue,"idempotency_key":"live-"+uuid4().hex})
        response.raise_for_status()
        task=response.json()
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            status=client.get("/api/v1/tasks/"+task["task_id"]).json()
            if status["status"] in {"completed","failed","cancelled"}: break
            time.sleep(0.2)
        assert status["status"]=="completed",status
        events=[]
        with client.stream("GET","/api/v1/tasks/"+task["task_id"]+"/events") as stream:
            stream.raise_for_status()
            for line in stream.iter_lines():
                if line.startswith("event: "): events.append(line[7:])
        assert events==["task_started","task_completed"],events
        results.append({"queue":queue,"task_id":task["task_id"],"status":status["status"],"events":events})
engine=make_engine(settings)
with engine.connect() as conn:
    counts={name:conn.scalar(text('SELECT count(*) FROM public."'+name.replace('"','""')+'"')) for name in inspect(conn).get_table_names(schema="public")}
engine.dispose()
root=Path(__file__).resolve().parents[2]
before=json.loads((root/"evidence/stage4/resources-before.json").read_text(encoding="utf-8"))
assert counts==before["public_table_counts"],"Historical public table counts changed"
report={"postgres_schema":"hub_v1","redis_db":2,"queues":results,"public_table_counts_unchanged":True}
(root/"evidence/stage4/t1-live.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
print(json.dumps(report,ensure_ascii=False))
