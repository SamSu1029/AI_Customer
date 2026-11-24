"""保存本次导入尝试实际发生的阶段和图片处理进度。"""

PROGRESS_KEY = "ingestion_progress"


def current_progress(task):
    progress = task.result.get(PROGRESS_KEY)
    return progress if progress and progress["attempt_id"] == task.attempt_id else None


def start_stage(task, node, at):
    progress = current_progress(task) or {"attempt_id": task.attempt_id, "stages": []}
    stage = {"node": node, "status": "running", "started_at": at.isoformat(), "finished_at": None}
    task.result = {**task.result, PROGRESS_KEY: {**progress, "stages": [*progress["stages"], stage]}}


def finish_stage(task, status, at, *, node=None):
    progress = current_progress(task)
    if not progress or not progress["stages"]:
        return
    *done, stage = progress["stages"]
    if stage["status"] != "running" or (node is not None and stage["node"] != node):
        return
    finished = {**stage, "status": status, "finished_at": at.isoformat()}
    task.result = {**task.result, PROGRESS_KEY: {**progress, "stages": [*done, finished]}}


def record_images(task, counts):
    progress = current_progress(task)
    if progress:
        task.result = {**task.result, PROGRESS_KEY: {**progress, "images": counts}}
