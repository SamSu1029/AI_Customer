"""用一条合成导入验证本机 Worker 退出、取消与安全重试。"""
import argparse
import hashlib
import json
import time
from datetime import datetime
from pathlib import Path
from socket import gethostname

import psutil
from sqlalchemy import select

from app.database import make_engine
from app.ingestion_recovery import WORKER_RESULT_KEY
from app.integrations.minio import MinioStorage
from app.models import Task
from scripts.verify_import_live import ROOT, LiveImport, png

UNFINISHED = (Task.status.in_(["queued", "running"]) |
              ((Task.status == "cancelled") & Task.cancel_requested & (Task.phase != "cancelled")))


def inflight(conn):
    return conn.execute(select(Task.id, Task.kind, Task.status).where(UNFINISHED)).all()


def owned_worker(identity, attempt):
    record = json.loads((ROOT / "logs/runtime-v1.json").read_text(encoding="utf-8-sig"))
    assert Path(record["project"]).resolve() == ROOT.resolve()
    entry, = [p for p in record["processes"] if p["name"] == "ingestion"]
    launcher = psutil.Process(entry["pid"])
    started = datetime.fromisoformat(entry["started_at"]).timestamp()
    assert abs(launcher.create_time() - started) < 0.01
    assert Path(launcher.exe()).resolve() == Path(entry["executable"]).resolve()
    pid = identity["pid"]
    assert identity["attempt_id"] == attempt and identity["host"] == gethostname().casefold()
    assert pid in {launcher.pid, *(p.pid for p in launcher.children(recursive=True))}
    target = psutil.Process(pid)
    args = target.cmdline()
    assert "celery" in args and "app.worker_app:celery_app" in args
    assert args[args.index("-Q") + 1] == "hub_ingestion"
    assert Path(target.cwd()).resolve() == ROOT / "backend"
    assert target.create_time() == identity["started_at"]
    return target


def wait_claim(conn, task_id, phase="embed_chunks"):
    elapsed = time.monotonic() + 90
    while time.monotonic() < elapsed:
        row = conn.execute(select(Task.status, Task.phase, Task.attempt_id, Task.result)
                           .where(Task.id == task_id)).one()
        if row.status == "running" and row.phase == phase:
            return row.attempt_id, row.result[WORKER_RESULT_KEY]
        assert row.status in {"queued", "running"}, (task_id, row.status, row.phase)
        time.sleep(0.02)
    raise AssertionError("导入 Worker 未抢占合成任务")


def recovery_files(run, label):
    name = f"恢复验收-{run.marker}"
    image = png(b"\xef\x81\x20")
    markdown = f"# 合成{label}\n\n![色板](images/panel.png)\n\n" + "\n\n".join(
        f"第{i}段 {run.marker}\n" + "验证内容保存、处理、索引和执行恢复。" * 42 for i in range(50)
    )
    return [
        ("files", (f"{name}/说明.md", markdown.encode(), "text/markdown")),
        ("attachments", (f"{name}/images/panel.png", image, "image/png")),
    ], image


def interrupt(run):
    engine = make_engine(run.settings)
    try:
        with engine.connect() as conn:
            assert not inflight(conn), "还有其他任务，保持 Worker 运行"
            result = run.submit(recovery_files(run, "中断恢复")[0], "recover")
            assert len(result["items"]) == 1 and not result["errors"], result["errors"]
            item = result["items"][0]
            run.record("submitted", item)
            task_id = item["task_id"]
            path = f"/tasks/{task_id}"
            attempt, identity = wait_claim(conn, task_id)
            target = owned_worker(identity, attempt)
            assert inflight(conn) == [(task_id, "knowledge_import", "running")]
            target.suspend()
            terminated = False
            try:
                active = run.get(path).json()
                assert active["attempt_id"] == attempt and active["status"] == "running"
                rejected = run.client.post(path + "/retry", headers=run.manager)
                assert rejected.status_code == 409
                assert inflight(conn) == [(task_id, "knowledge_import", "running")]
                run.record("live_worker_blocks_retry", {"attempt_id": attempt, "retry_http": 409,
                                                         "fault_injection": "owned Windows Worker suspended"})
                target.terminate()
                terminated = True
                target.wait(timeout=12)
            finally:
                if not terminated and target.is_running():
                    target.resume()

            interrupted = run.wait(item, "interrupted")
            assert interrupted["attempt_id"] == attempt and interrupted["error_code"] == "IMPORT_WORKER_EXITED"
            run.record("worker_exit_detected", {"attempt_id": attempt, "phase": interrupted["phase"],
                                                "error_code": interrupted["error_code"],
                                                "fault_injection": "owned Windows Worker terminated"})
            queued = run.post(path + "/retry").json()
            assert queued["attempt_id"] != attempt and queued["status"] == queued["phase"] == "queued"
            cancelled = run.post(path + "/cancel").json()
            assert cancelled["attempt_id"] == queued["attempt_id"]
            assert cancelled["status"] == cancelled["phase"] == "cancelled"
            run.record("queued_retry_cancelled", {"attempt_id": queued["attempt_id"], "status": "cancelled"})
            assert not inflight(conn), "有新增任务，请协调后恢复 Worker"
    finally:
        engine.dispose()


def finish(run):
    item = run.report["steps"]["submitted"]
    assert "queued_retry_cancelled" in run.report["steps"]
    latest = run.post(f"/tasks/{item['task_id']}/retry").json()
    earlier = {run.report["steps"][key]["attempt_id"] for key in ("worker_exit_detected", "queued_retry_cancelled")}
    assert latest["attempt_id"] not in earlier
    completed = run.wait(item, seconds=240)
    assert completed["attempt_id"] == latest["attempt_id"] and completed["error_code"] is None
    rev = run.revision(item)
    assert rev["status"] == "ready"
    rows = verify_asset(run, item, rev, completed)
    events = run.verify_sse(item)
    assert events.count("task_started") == events.count("task_completed") == 1
    run.record("recovered", {**item, "attempt_id": latest["attempt_id"], "chunks": len(rows),
                             "dense_sparse_index_verified": True, "events": events,
                             "restored_image_sha256": hashlib.sha256(png(b"\xef\x81\x20")).hexdigest(),
                             "vision_description": completed["result"]["images"][0]["description"]})


def verify_asset(run, item, revision, task):
    image = png(b"\xef\x81\x20")
    entry, = task["result"]["images"]
    assert entry["status"] == "described" and entry["description"]
    assert entry["description"] in run.preview(item).text
    path = f"/knowledge/{item['document_id']}/revisions/{item['revision_id']}/assets/panel.png"
    assert run.get(path).content == image
    rows = run.verify_index(item, revision)
    assert any(entry["object_key"] in row["image_object_keys"] for row in rows)
    return rows


def fail_and_cancel(run):
    engine = make_engine(run.settings)
    storage = MinioStorage.from_settings(run.settings)
    prior = json.loads((run.report_path.with_name("t2-nonpdf-recovery-live.json")).read_text(encoding="utf-8"))
    done = prior["steps"]["recovered"]
    try:
        with engine.connect() as conn:
            assert not inflight(conn), "有在途任务，保持 Worker 运行"
            proof = conn.scalar(select(Task.result).where(Task.id == done["task_id"]))[WORKER_RESULT_KEY]
            target = owned_worker(proof, done["attempt_id"])
            files, original = recovery_files(run, "失败重试及协作取消")
            target.suspend()
            try:
                answer = run.submit(files, "checksum")
                assert len(answer["items"]) == 1 and not answer["errors"], answer["errors"]
                item = answer["items"][0]
                run.record("submitted", item)
                path = f"/tasks/{item['task_id']}"
                original_task = run.get(path).json()
                assert original_task["status"] == "queued"
                asset = original_task["result"]["uploaded_images"]["panel.png"]
                key = f"knowledge_hub/v1/{item['document_id']}/{item['revision_id']}/images/panel.png"
                assert key == asset["object_key"] and asset["sha256"] == hashlib.sha256(original).hexdigest()
                assert storage.download_bytes(object_name=key) == original
                storage.upload_bytes(object_name=key, content=b"synthetic checksum fault", content_type="image/png")
            finally:
                target.resume()
            try:
                failed = run.wait(item, "failed")
                assert failed["error_code"] == "IMAGE_HASH_MISMATCH"
                run.record("injected_checksum_failure", {"attempt_id": failed["attempt_id"],
                                                         "error_code": failed["error_code"]})
            finally:
                storage.upload_bytes(object_name=key, content=original, content_type="image/png")

            retry = run.post(path + "/retry").json()
            completed = run.wait(item, seconds=240)
            assert completed["attempt_id"] == retry["attempt_id"] != failed["attempt_id"]
            revision = run.revision(item)
            rows = verify_asset(run, item, revision, completed)
            run.record("failed_attempt_recovered", {
                **item, "attempt_id": retry["attempt_id"], "chunks": len(rows),
                "dense_sparse_index_verified": True, "original_attachment_restored": True,
            })

            # 取消验证复用相同正文结构，去掉图片以避免重复调用视觉模型。
            cancel_body = files[0][1][1].replace(b"![", b"Attachment example [", 1)
            created = run.submit([("files", (f"协作取消-{run.marker}.md", cancel_body, "text/markdown"))], "cancel")
            assert len(created["items"]) == 1 and not created["errors"], created["errors"]
            item = created["items"][0]
            path = f"/tasks/{item['task_id']}"
            run.record("cancel_submitted", item)
            attempt, identity = wait_claim(conn, item["task_id"])
            target = owned_worker(identity, attempt)
            assert inflight(conn) == [(item["task_id"], "knowledge_import", "running")]
            target.suspend()
            try:
                cancelled = run.post(path + "/cancel").json()
                assert cancelled["status"] == "cancelled" and cancelled["phase"] != "cancelled"
                assert run.client.post(path + "/retry", headers=run.manager).status_code == 409
                run.record("running_cancel_blocks_early_retry", {"attempt_id": attempt, "retry_http": 409})
            finally:
                target.resume()
            for _ in range(150):
                cancelled = run.get(path).json()
                if cancelled["phase"] == "cancelled":
                    break
                time.sleep(0.2)
            assert cancelled["attempt_id"] == attempt and cancelled["phase"] == "cancelled"
            last = run.post(path + "/retry").json()
            assert last["attempt_id"] != attempt
            completed = run.wait(item, seconds=240)
            assert completed["attempt_id"] == last["attempt_id"]
            revision = run.revision(item)
            assert revision["status"] == "ready"
            rows = run.verify_index(item, revision)
            run.record("cancelled_attempt_recovered", {
                **item, "attempt_id": last["attempt_id"], "chunks": len(rows),
                "dense_sparse_index_verified": True,
            })
    finally:
        engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["interrupt", "finish", "failure"])
    args = parser.parse_args()
    report_name = "t2-nonpdf-fail-cancel-live.json" if args.phase == "failure" else "t2-nonpdf-recovery-live.json"
    run = LiveImport(report_name, resume=args.phase == "finish")
    try:
        {"interrupt": interrupt, "finish": finish, "failure": fail_and_cancel}[args.phase](run)
    finally:
        run.client.close()
