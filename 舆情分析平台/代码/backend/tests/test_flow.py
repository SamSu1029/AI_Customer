"""验证计数/权限/引用/幂等/恢复风险，不将mock通过当作模型质量验收。"""
import os,sys,json,tempfile
from pathlib import Path
os.environ["OPINION_RUNTIME"]=str(Path(__file__).resolve().parents[2]/"runtime"/"pytest")
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pytest
from fastapi.testclient import TestClient
from app import db
from app.main import app
from app.worker import process_one,recover
from app.metrics import risk
@pytest.fixture
def client():
    db.meta.drop_all(db.engine);db.init_db()
    with TestClient(app) as c:
        login(c);yield c
def login(c,role="analyst"):
    r=c.post("/api/auth/login",json={"username":role,"password":"Demo2026!"})
    assert r.status_code==200,r.text
    c.headers["X-CSRF-Token"]=r.json()["csrf"]
def finish(c,response):
    assert response.status_code==202,response.text
    job_id=response.json()["job_id"];assert process_one()
    job=c.get("/api/jobs/"+job_id).json()
    assert job["status"] in ["succeeded","partial"],job
    return job
def load(c,name="raw"):
    rows=c.get("/api/fixtures/"+name).json()
    return finish(c,c.post("/api/imports",json={"topic_id":"T001","rows":rows,"request_key":db.uid("import")}))
def analyze(c):
    j=finish(c,c.post("/api/topics/T001/runs",json={"start":"2026-11-20T09:00:00+08:00","end":"2026-11-20T11:00:00+08:00","request_key":db.uid("run")}))
    return c.get("/api/dashboard",params={"run_id":j["result_ref"]["id"]}).json()
def test_normal_dedup_and_late(client):
    load(client);run=analyze(client)
    p=run["results"]["topic"]["period"];event=run["results"]["events"]["E001"]
    assert (p["raw"],p["unique"],p["negative"])==(14,12,7)
    assert event["risk"]["score"]==92.5
    assert event["risk"]["growth"]==5
    assert len(event["propagation_edges"])==3
    assert event["timeline"][0]["id"]=="M01"
    load(client);again=analyze(client)
    assert again["results"]["topic"]["period"]["raw"]==14
    assert len(client.get("/api/alerts").json())==1
    load(client,"late");late=analyze(client)["results"]["events"]["E001"]
    assert late["risk"]["score"]==82.5 and late["risk"]["growth"]==2
def test_roles_and_csrf(client):
    assert client.patch("/api/settings",json={}).status_code==403
    login(client,"admin")
    assert client.post("/api/imports",json={}).status_code==403
    client.headers["X-CSRF-Token"]="wrong"
    assert client.post("/api/auth/logout").status_code==403
    client.cookies.clear()
    assert client.get("/api/reports").status_code==401
def test_import_invalid_and_conflict(client):
    rows=client.get("/api/fixtures/raw").json()
    rows[0]["likes"]=-1
    j=finish(client,client.post("/api/imports",json={"rows":rows,"request_key":"invalid"}))
    batch=client.get("/api/batches/"+j["result_ref"]["id"]).json()
    assert batch["counts"]["invalid"]==1 and batch["counts"]["inserted"]==13
    altered={**rows[1],"raw_text":"澄星 同ID改变正文"}
    j=finish(client,client.post("/api/imports",json={"rows":[altered],"request_key":"conflict"}))
    assert client.get("/api/batches/"+j["result_ref"]["id"]).json()["counts"]["invalid"]==1
def test_force_unique_and_filters(client):
    load(client);run=analyze(client)
    result=client.get("/api/contents",params={"source_type":"short_video","sentiment":"negative","risk_level":"S"}).json()
    assert result["total"]==2
    assert client.patch("/api/contents/M13/correction",json={"force_unique":True,"reason":"测试独立计数"}).status_code==200
    assert analyze(client)["results"]["topic"]["period"]["unique"]==13
def test_risk_zero_and_unknown():
    base={"unique":3,"negative":3,"negative_rate":1,"unknown":0,"missing_interactions":0,"interaction_proxy":0}
    r=risk(base,{"negative":0},[],db.DEFAULT_RULES)
    assert r["growth"] is None and "新增负向聚集" in r["reasons"]
    r=risk({**base,"unique":0,"negative":0,"negative_rate":None},{"negative":0},[],db.DEFAULT_RULES)
    assert r["score"] is None and r["risk_status"]=="unknown" and r["growth"]==0
def test_disposition_report_and_freeze(client):
    load(client);run=analyze(client)
    login(client,"pr")
    payload={"type":"disposition","run_id":run["id"],"from_state":"tracking","to_state":"verified","reason":"仅核实模拟公告存在","evidence_ids":["M12"],"request_key":"verify"}
    assert client.post("/api/events/E001/actions",json=payload).status_code==200
    assert client.post("/api/events/E001/actions",json={**payload,"request_key":"stale"}).status_code==409
    assert client.post("/api/events/E001/actions",json={**payload,"from_state":"verified","to_state":"refuting","evidence_ids":[],"request_key":"noevidence"}).status_code==422
    draft=finish(client,client.post("/api/events/E001/drafts",json={"request_key":"draft"}))
    assert draft["result_ref"]["type"]=="draft"
    login(client)
    j=finish(client,client.post("/api/reports",json={"run_id":run["id"],"event_id":"E001","kind":"event","request_key":"report"}))
    rid=j["result_ref"]["id"]
    assert client.post("/api/reports/"+rid+"/exports",json={"format":"md","request_key":"md0"}).status_code==422
    client.post("/api/reports/"+rid+"/review")
    finish(client,client.post("/api/reports/"+rid+"/exports",json={"format":"md","request_key":"md"}))
    original=client.get("/api/reports/"+rid).json()["markdown"]
    assert "92.5" in original and "58.33%" in original and "未执行识别" in original
    load(client,"late");analyze(client)
    assert client.get("/api/reports/"+rid).json()["markdown"]==original
    assert client.get("/api/reports/"+rid+"/files/md").status_code==200
    login(client,"pr")
    assert client.get("/api/reports/"+rid+"/files/md").status_code==403
def test_worker_recovery_and_idempotency(client):
    body={"rows":[],"request_key":"same"}
    a=client.post("/api/imports",json=body).json();b=client.post("/api/imports",json=body).json()
    assert a["job_id"]==b["job_id"]
    with db.engine.begin() as conn:
        j=db.get(conn,db.jobs,a["job_id"]);j["status"]="running";db.put(conn,db.jobs,j)
    recover();j=client.get("/api/jobs/"+a["job_id"]).json()
    assert j["error_code"]=="WORKER_RESTARTED"
    assert client.post("/api/jobs/"+j["id"]+"/retry").status_code==202
    assert process_one()
def test_live_not_configured_not_mock(client,monkeypatch):
    monkeypatch.delenv("OPINION_LLM_KEY",raising=False)
    load(client)
    response=client.post("/api/topics/T001/runs",json={"start":"2026-11-20T09:00:00+08:00","end":"2026-11-20T11:00:00+08:00","llm_mode":"live","embedding_mode":"local","request_key":"no-live"})
    j=finish(client,response)
    assert j["status"]=="partial"
    run=client.get("/api/dashboard").json()
    assert run["llm_mode"]=="live" and run["results"]["topic"]["period"]["unknown"]==12
    assert run["results"]["errors"] and not run["results"]["events"]
