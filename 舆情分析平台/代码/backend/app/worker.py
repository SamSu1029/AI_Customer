"""单worker：无租约。重启把遗留running标失败，用户可整项重试。"""
import json,time,sys,os
from sqlalchemy import select
from . import db
from .agent_runner import execute_investigation
from .ingestion import import_rows
from .analysis import analyze
from .investigations import recover_running
from .reporting import make_report,export_report
from .llm import ModelClient
def recover():
    with db.engine.begin() as conn:
        for job in db.all_rows(conn,db.jobs,status="running"):
            if job["kind"] == "investigate":
                continue
            job.update(status="failed",error_code="WORKER_RESTARTED",error_message="worker上次退出，点击重试整项任务",finished_at=db.now())
            db.put(conn,db.jobs,job)
    recover_running()
def execute(job):
    p=job["payload"];kind=job["kind"]
    if kind=="import":
        with db.engine.begin() as conn: result=import_rows(conn,p,job["id"])
        return {"type":"batch","id":result["id"]},bool(result["counts"]["invalid"])
    if kind=="analyze":
        result,partial=analyze(p,job["id"])
        return {"type":"run","id":result["id"]},partial
    if kind=="report":
        result=make_report(p,job["id"])
        with db.engine.begin() as conn:db.put(conn,db.reports,result)
        return {"type":"report","id":result["id"]},False
    if kind=="draft":
        frozen=p["frozen"]
        client=ModelClient(frozen["llm_mode"],frozen["config"]["model"])
        result={"id":"D"+job["id"],"job_id":job["id"],"event_id":p["event_id"],"run_id":frozen["run_id"],"body":client.narrative(frozen["evidence"]),"llm_mode":frozen["llm_mode"],"embedding_mode":frozen["embedding_mode"],"review_status":"draft","updated_at":db.now()}
        result["usage"]={"calls":client.calls,"input_tokens":client.input_tokens,"output_tokens":client.output_tokens,"known":client.usage_known}
        result["model"]=client.model if client.mode=="live" else "explicit-fixture"
        with db.engine.begin() as conn:db.put(conn,db.drafts,result)
        return {"type":"draft","id":result["id"]},False
    if kind=="export_pdf":
        with db.engine.connect() as conn:report=db.get(conn,db.reports,p["report_id"])
        fmt=p["format"]
        try:output=export_report(report,fmt)
        except Exception:
            with db.engine.begin() as conn:
                report=db.get(conn,db.reports,p["report_id"]);report["exports"][fmt]={"status":"failed","error":"EXPORT_FAILED"}
                db.put(conn,db.reports,report)
            raise RuntimeError("EXPORT_FAILED: 检查Chromium/中文字体及本项目日志")
        with db.engine.begin() as conn:
            report=db.get(conn,db.reports,p["report_id"]);report["exports"][fmt]=output
            db.put(conn,db.reports,report)
        return {"type":"export","id":report["id"],"format":fmt},False
    raise ValueError("UNKNOWN_JOB")
def process_one():
    with db.engine.begin() as conn:
        waiting=sorted(db.all_rows(conn,db.jobs,status="queued"),key=lambda j:j["created_at"])
        if not waiting:return False
        job=waiting[0]
        if job["kind"] != "investigate":
            job.update(status="running",stage=job["kind"],started_at=db.now(),attempt_count=job.get("attempt_count",0)+1,error_code=None,error_message=None)
            db.put(conn,db.jobs,job)
    if job["kind"] == "investigate":
        execute_investigation(job["id"])
        return True
    try:
        result,partial=execute(job);job.update(status="partial" if partial else "succeeded",result_ref=result)
    except Exception as exc:
        job.update(status="failed",error_code=str(exc).split(":")[0][:100],error_message=str(exc)[:400])
    job.update(finished_at=db.now(),stage="finished")
    job["attempts"]=(job.get("attempts",[])+[{k:job.get(k) for k in ["started_at","finished_at","status","error_code"]}])[-5:]
    with db.engine.begin() as conn:db.put(conn,db.jobs,job)
    return True
def main():
    if os.getenv("OPINION_MODEL_CONFIG"):
        from .authorized_config import load_model_config
        load_model_config(os.environ["OPINION_MODEL_CONFIG"], model=os.getenv("OPINION_LLM_MODEL_OVERRIDE"))
    db.init_db()
    # OS文件锁随进程退出释放，只阻止误启动第二个worker，不引入调度租约。
    lock=(db.RUNTIME/"worker.lock").open("a+b");lock.seek(0);lock.write(b"1");lock.flush();lock.seek(0)
    try:
        if sys.platform=="win32":
            import msvcrt;msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl;fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except OSError:raise SystemExit("已有本项目worker运行，未更改任务状态")
    recover()
    print("Opinion worker ready",flush=True)
    while True:
        if not process_one():time.sleep(1)
if __name__=="__main__":main()
