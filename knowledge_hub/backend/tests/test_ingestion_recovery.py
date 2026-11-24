import subprocess
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import psutil

from app import ingestion_recovery, ingestion_service
from app.errors import ExternalServiceError
from app.ingestion_limits import MAX_CHUNKS_PER_REVISION
from app.ingestion_progress import start_stage
from app.ingestion_recovery import WORKER_RESULT_KEY
from app.integrations.minio import MinioStorage
from app.models import Revision, Task
from test_knowledge import imports, ready, upload


def test_worker_exit_is_required_before_retry_and_preserves_publication(imports, login):
    client, sessions = imports
    curator, admin = login("curator"), login("admin")
    original = upload(client, curator)["items"][0]
    ready(sessions, original, text="已发布旧版")
    unit_url = f"/api/v1/knowledge/{original['document_id']}"
    client.post(unit_url + "/publish", headers=curator, json={
        "revision_id": original["revision_id"], "expected_row_version": 1,
    }).raise_for_status()
    edit = {
        "provenance_revision_id": original["revision_id"],
        "expected_row_version": 2,
        "chunks": [{"content": "修订草稿"}],
    }
    revised = client.post(unit_url + "/revisions", headers=curator, json=edit).raise_for_status().json()
    task_id = revised["task_id"]
    task_url = f"/api/v1/tasks/{task_id}"

    # 子进程模拟执行权持有者。只有它退出后，系统才能中断旧尝试。
    with subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"],
                          stdin=subprocess.PIPE) as worker:
        with sessions() as db:
            task = db.get(Task, task_id)
            attempt = task.attempt_id
            task.status, task.phase = "running", "embed_chunks"
            task.result = {
                **task.result, "warnings": ["图片未生成描述"], "mineru_batch_id": "saved-batch",
            }
            db.commit()
        # 旧任务缺身份时，不以任务时间或新的 API 请求推断进程已经退出。
        assert client.get(task_url, headers=curator).json()["status"] == "running"
        assert client.post(task_url + "/retry", headers=curator).status_code == 409

        identity = {
            **ingestion_recovery.worker_identity(attempt),
            "pid": worker.pid,
            "started_at": psutil.Process(worker.pid).create_time(),
        }
        with sessions() as db:
            task = db.get(Task, task_id)
            task.result = {**task.result, WORKER_RESULT_KEY: identity}
            start_stage(task, "embed_chunks", datetime.now(timezone.utc))
            db.commit()
        live = client.get(task_url, headers=curator).json()
        assert live["status"] == "running" and WORKER_RESULT_KEY not in live["result"]
        assert client.post(task_url + "/retry", headers=curator).status_code == 409
        worker.communicate(timeout=10)

    detail = client.get(unit_url, headers=curator).json()
    job = next(rev["job"] for rev in detail["revisions"] if rev["id"] == revised["revision_id"])
    assert job["status"] == "interrupted" and job["error_code"] == "IMPORT_WORKER_EXITED"
    assert job["phase"] == "embed_chunks"
    stage = job["result"]["ingestion_progress"]["stages"][-1]
    assert stage["status"] == "interrupted" and stage["finished_at"] is not None
    assert detail["active_revision_id"] == original["revision_id"]
    assert client.get(unit_url + "/source", headers=admin).text == "已发布旧版"

    retried = client.post(task_url + "/retry", headers=curator).raise_for_status().json()
    assert retried["attempt_id"] != attempt and retried["status"] == retried["phase"] == "queued"
    assert retried["result"]["mineru_batch_id"] == "saved-batch"
    assert retried["result"]["warnings"] and "error_message" not in retried["result"]
    with sessions() as db:
        assert db.get(Revision, revised["revision_id"]).status == "pending"
    publisher = SimpleNamespace(publish=lambda *args: None)
    ingestion_service.execute_import(sessions, publisher, task_id, attempt)
    completed_url = f"/api/v1/tasks/{original['task_id']}/retry"
    assert client.post(completed_url, headers=curator).json()["status"] == "completed"
    assert client.get(task_url, headers=curator).json()["attempt_id"] == retried["attempt_id"]

    # 调用方可以直接重试，未先读取快照也能在同一事务恢复并创建新尝试。
    direct = upload(client, curator, name="direct.md", content=b"# direct")["items"][0]
    with sessions() as db:
        task = db.get(Task, direct["task_id"])
        previous = task.attempt_id
        task.status, task.phase = "running", "embed_chunks"
        task.result = {**task.result, WORKER_RESULT_KEY: {**identity, "attempt_id": previous}}
        db.commit()
    resumed = client.post(f"/api/v1/tasks/{direct['task_id']}/retry", headers=curator).raise_for_status().json()
    assert resumed["status"] == resumed["phase"] == "queued" and resumed["attempt_id"] != previous


def test_cancel_after_retry_waits_for_the_current_worker(imports, login, tmp_path, monkeypatch):
    client, sessions = imports
    curator = login("curator")
    item = upload(client, curator)["items"][0]
    task_id = item["task_id"]
    task_url = f"/api/v1/tasks/{task_id}"
    assert client.post(task_url + "/cancel", headers=curator).json()["phase"] == "cancelled"
    retried = client.post(task_url + "/retry", headers=curator).raise_for_status().json()
    assert retried["phase"] == "queued"

    def cancel_during_download(**_):
        task = client.get(task_url, headers=curator).json()
        assert task["status"] == "running" and task["phase"] == "prepare"
        cancelled = client.post(task_url + "/cancel", headers=curator).raise_for_status().json()
        assert cancelled["status"] == "cancelled" and cancelled["phase"] == "prepare"
        assert client.post(task_url + "/retry", headers=curator).status_code == 409
        raise ExternalServiceError("模拟取消期间遇到存储错误")

    monkeypatch.setattr(ingestion_service, "get_settings", lambda: SimpleNamespace(workspace_dir=tmp_path))
    monkeypatch.setattr(MinioStorage, "from_settings", lambda _: SimpleNamespace(download_file=cancel_during_download))
    events = []
    ingestion_service.execute_import(sessions, SimpleNamespace(publish=lambda *args: events.append(args)),
                                     task_id, retried["attempt_id"])
    assert events[-1][2] == "task_cancelled"
    final = client.get(task_url, headers=curator).json()
    assert final["status"] == final["phase"] == "cancelled" and final["error_code"] is None
    stage = final["result"]["ingestion_progress"]["stages"][-1]
    assert stage["node"] == "prepare" and stage["status"] == "cancelled" and stage["finished_at"]
    assert client.post(task_url + "/retry", headers=curator).raise_for_status().json()["phase"] == "queued"


def test_edit_accepts_more_than_256_chunks_but_keeps_import_limit(imports, login):
    client, sessions = imports
    curator = login("curator")
    item = upload(client, curator)["items"][0]
    ready(sessions, item)
    url = f"/api/v1/knowledge/{item['document_id']}/revisions"
    payload = {
        "provenance_revision_id": item["revision_id"],
        "expected_row_version": 1,
        "chunks": [{"content": "切片"}] * (MAX_CHUNKS_PER_REVISION + 1),
    }
    assert client.post(url, headers=curator, json=payload).status_code == 422
    payload["chunks"] = [{"content": f"切片 {index}"} for index in range(257)]
    response = client.post(url, headers=curator, json=payload)
    assert response.status_code == 202
    with sessions() as db:
        revision = db.get(Revision, response.json()["revision_id"])
        assert len(revision.requested_chunks) == 257
