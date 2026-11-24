"""FastAPI业务入口。三角色在服务端检查，页面隐藏按钮不是权限边界。"""
import json,secrets
from datetime import datetime,timedelta,timezone
from pathlib import Path
from contextlib import asynccontextmanager
from fastapi import FastAPI,Request,HTTPException,Depends
from fastapi.responses import JSONResponse,FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import IntegrityError
from . import db, investigation_adoption, investigations
from .agent_budget import InvestigationError
from .schemas import TopicInput,RunInput
from .reporting import freeze
from .ingestion import dt
@asynccontextmanager
async def lifespan(app):
    db.init_db();yield
app=FastAPI(title="澄观舆情研判",lifespan=lifespan)
def fail(code,message,status=422):raise HTTPException(status,{"code":code,"message":message})
@app.exception_handler(HTTPException)
async def http_error(request,exc):return JSONResponse(status_code=exc.status_code,content=exc.detail if isinstance(exc.detail,dict) else {"code":"HTTP_ERROR","message":exc.detail})
@app.exception_handler(InvestigationError)
async def investigation_error(request, exc):
    return JSONResponse(status_code=exc.http_status, content={"code": exc.code, "message": exc.message})
def current(request:Request):
    token=request.cookies.get("opinion_session")
    if not token:fail("UNAUTHORIZED","请先登录",401)
    with db.engine.connect() as conn:
        user=next((u for u in db.all_rows(conn,db.users) if u.get("session_token_hash")==db.digest(token)),None)
    if not user or not user["enabled"] or not user.get("session_expires_at") or user["session_expires_at"]<db.now():fail("UNAUTHORIZED","会话已失效",401)
    if request.method not in ["GET","HEAD"] and not secrets.compare_digest(request.headers.get("X-CSRF-Token",""),user.get("csrf","")):fail("CSRF","请求校验失败",403)
    return user
def allow(user,*roles):
    if user["role"] not in roles:fail("FORBIDDEN","当前角色无此操作权限",403)
def required(conn,tbl,id):
    found=db.get(conn,tbl,id)
    if not found:fail("NOT_FOUND","记录不存在",404)
    return found
def config(conn,topic_id):
    s=required(conn,db.settings,"1")
    return {"topic":required(conn,db.topics,topic_id),"sources":s["sources"],"rules":s["rules"],"model":s["model"]}
def enqueue(conn,kind,payload,key,user):
    if not key or len(key)>200:fail("REQUEST_KEY","缺少请求标识")
    scoped=user["id"]+":"+key
    found=db.all_rows(conn,db.jobs,request_key=scoped)
    if found:
        old=found[0]
        if old["kind"]!=kind or old["payload_hash"]!=db.digest(payload):fail("REQUEST_CONFLICT","同一请求标识对应不同内容",409)
        return {"job_id":old["id"],"status":old["status"]}
    item={"id":db.uid("J"),"status":"queued","request_key":scoped,"created_by":user["id"],"kind":kind,"payload":payload,"payload_hash":db.digest(payload),"created_at":db.now(),"attempt_count":0,"attempts":[]}
    db.put(conn,db.jobs,item);return {"job_id":item["id"],"status":"queued"}
@app.get("/api/health")
def health():return {"status":"ok","service":"opinion","tables":len(db.meta.tables)}
@app.post("/api/auth/login")
def login(body:dict):
    with db.engine.begin() as conn:
        found=db.all_rows(conn,db.users,username=body.get("username",""))
        user=found[0] if found else None
        if not user or not user["enabled"] or not db.password_ok(body.get("password",""),user["password_hash"]):fail("LOGIN_FAILED","账号或密码错误",401)
        token=secrets.token_urlsafe(32);csrf=secrets.token_urlsafe(24)
        user.update(session_token_hash=db.digest(token),session_expires_at=(datetime.now(timezone.utc)+timedelta(hours=8)).isoformat(),csrf=csrf)
        db.put(conn,db.users,user)
    response=JSONResponse({"username":user["username"],"role":user["role"],"csrf":csrf})
    response.set_cookie("opinion_session",token,httponly=True,samesite="strict",max_age=28800)
    return response
@app.get("/api/auth/me")
def me(user=Depends(current)):return {"username":user["username"],"role":user["role"],"csrf":user["csrf"]}
@app.post("/api/auth/logout")
def logout(user=Depends(current)):
    with db.engine.begin() as conn:
        user["session_token_hash"]=None;db.put(conn,db.users,user)
    response=JSONResponse({"ok":True});response.delete_cookie("opinion_session");return response
@app.get("/api/topics")
def topics(user=Depends(current)):
    with db.engine.connect() as conn:return db.all_rows(conn,db.topics)
@app.post("/api/topics")
def create_topic(body:TopicInput,user=Depends(current)):
    allow(user,"analyst")
    with db.engine.begin() as conn:return db.put(conn,db.topics,{"id":db.uid("T"),**body.model_dump(),"updated_at":db.now(),"updated_by":user["id"]})
@app.patch("/api/topics/{id}")
def edit_topic(id:str,body:TopicInput,user=Depends(current)):
    allow(user,"analyst")
    if any(not x.strip() for x in body.include_any):fail("EMPTY_KEYWORD","主题词不能空白")
    with db.engine.begin() as conn:
        required(conn,db.topics,id)
        return db.put(conn,db.topics,{"id":id,**body.model_dump(),"updated_at":db.now(),"updated_by":user["id"]})
@app.get("/api/settings")
def settings(user=Depends(current)):
    with db.engine.connect() as conn:return required(conn,db.settings,"1")
@app.patch("/api/settings")
def edit_settings(body:dict,user=Depends(current)):
    allow(user,"admin")
    try:
        rules=body["rules"];weights=rules["weights"];levels=rules["levels"]
        assert len(weights)==5 and all(isinstance(x,(int,float)) and x>=0 for x in weights) and abs(sum(weights)-1)<.000001
        assert len(levels)==3 and 100>=levels[0]>levels[1]>levels[2]>=0
        assert rules["interaction_scale"]>0 and rules["min_negative"]>=1 and 0<=rules["high_weight"]<=1 and rules["growth_threshold"]>=0
        assert isinstance(rules["sensitive_words"],list) and all(isinstance(x,str) and x for x in rules["sensitive_words"])
        sources=body["sources"];assert {s["id"] for s in sources}=={"SOC","NEWS","FORUM","VIDEO"}
        assert {s["type"] for s in sources}=={"social","news","forum","short_video"}
        assert all(type(s["enabled"]) is bool for s in sources)
        model=body["model"];assert 1<=model["max_calls"]<=40 and 1<=model["max_input_tokens"]<=80000 and 1<=model["max_output_tokens"]<=20000
    except (KeyError,AssertionError,TypeError):fail("INVALID_SETTINGS","配置不合法：权重和须为1、阈值递减、预算在上限内")
    with db.engine.begin() as conn:return db.put(conn,db.settings,{"id":"1","sources":sources,"rules":rules,"model":model,"updated_by":user["id"],"updated_at":db.now()})
@app.get("/api/fixtures/{name}")
def fixture(name:str,user=Depends(current)):
    if name not in ["raw","late"]:fail("NOT_FOUND","样本不存在",404)
    path=db.ROOT/"fixtures"/"electronics_v1"/(name+".jsonl")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
@app.post("/api/imports",status_code=202)
def imports(body:dict,user=Depends(current)):
    allow(user,"analyst");rows=body.get("rows")
    if not isinstance(rows,list):fail("INVALID_ROWS","需要JSON数组")
    if len(rows)>2000 or len(json.dumps(rows).encode())>10*1024*1024:fail("INPUT_LIMIT","最多2000行或10MB",413)
    with db.engine.begin() as conn:return enqueue(conn,"import",{"rows":rows,"config":config(conn,body.get("topic_id","T001"))},body.get("request_key"),user)
@app.get("/api/batches/{id}")
def batch(id:str,user=Depends(current)):
    with db.engine.connect() as conn:return required(conn,db.batches,id)
@app.post("/api/topics/{id}/runs",status_code=202)
def run(id:str,body:RunInput,user=Depends(current)):
    allow(user,"analyst")
    if body.llm_mode=="live" and body.embedding_mode!="local":fail("MODE_MISMATCH","live语义验收必须使用local聚类")
    with db.engine.begin() as conn:
        p=body.model_dump(mode="json");key=p.pop("request_key");p["config"]=config(conn,id)
        return enqueue(conn,"analyze",p,key,user)
@app.get("/api/jobs")
def jobs(user=Depends(current)):
    with db.engine.connect() as conn:
        rows=db.all_rows(conn,db.jobs)
        return [{k:v for k,v in j.items() if k not in ["payload","request_key","request_hash"]} for j in sorted(rows,key=lambda x:x["created_at"],reverse=True) if j["created_by"]==user["id"] or user["role"]=="admin"][:30]
@app.get("/api/jobs/{id}")
def job(id:str,user=Depends(current)):
    with db.engine.connect() as conn:
        j=required(conn,db.jobs,id)
        if j["created_by"]!=user["id"] and user["role"]!="admin":fail("FORBIDDEN","无任务权限",403)
        return {k:v for k,v in j.items() if k not in ["payload","request_key","request_hash"]}
@app.post("/api/jobs/{id}/retry",status_code=202)
def retry(id:str,user=Depends(current)):
    with db.engine.connect() as conn:
        kind = required(conn, db.jobs, id)["kind"]
    if kind == "investigate":
        return investigations.retry_failed(user, id)
    with db.engine.begin() as conn:
        j=required(conn,db.jobs,id)
        if j["created_by"]!=user["id"] and user["role"]!="admin":fail("FORBIDDEN","无任务权限",403)
        if j["status"] not in ["failed","partial"]:fail("BUSY","仅可重试失败或部分成功任务",409)
        j.update(status="queued",result_ref=None);db.put(conn,db.jobs,j);return {"job_id":id,"status":"queued"}
def load_run(conn,run_id,topic_id):
    if run_id:return required(conn,db.runs,run_id)
    available=db.all_rows(conn,db.runs,topic_id=topic_id)
    return max(available,key=lambda x:x["created_at"]) if available else None
@app.get("/api/dashboard")
def dashboard(topic_id:str="T001",run_id:str|None=None,user=Depends(current)):
    with db.engine.connect() as conn:
        r=load_run(conn,run_id,topic_id)
        return r or {"empty":True}
@app.get("/api/contents")
def contents(topic_id:str="T001",run_id:str|None=None,source_type:str="",sentiment:str="",risk_level:str="",start:str="",end:str="",page:int=1,page_size:int=20,user=Depends(current)):
    if page<1 or not 1<=page_size<=100:fail("PAGINATION","分页参数无效")
    try:
        left=dt(start if "+" in start or start.endswith("Z") else start+"+08:00") if start else None
        right=dt(end if "+" in end or end.endswith("Z") else end+"+08:00") if end else None
    except ValueError: fail("INVALID_TIME","筛选时间无效")
    with db.engine.connect() as conn:
        r=load_run(conn,run_id,topic_id)
        items=r["results"]["items"] if r else []
        rows=[i for i in items if (not source_type or i["source_type"]==source_type) and (not sentiment or i.get("sentiment")==sentiment) and (not left or dt(i["published_at"])>=left) and (not right or dt(i["published_at"])<right) and (not risk_level or r["results"]["events"].get(i.get("event_id"),{}).get("risk",{}).get("effective_level")==risk_level)]
        return {"total":len(rows),"items":rows[(page-1)*page_size:page*page_size],"run_id":r["id"] if r else None}
@app.get("/api/contents/{id}")
def content(id:str,user=Depends(current)):
    with db.engine.connect() as conn:return required(conn,db.contents,id)
@app.patch("/api/contents/{id}/correction")
def correction(id:str,body:dict,user=Depends(current)):
    allow(user,"analyst")
    if type(body.get("force_unique")) is not bool or not body.get("reason","").strip():fail("INVALID_CORRECTION","需要开关和校正理由")
    with db.engine.begin() as conn:
        row=required(conn,db.contents,id);row.update(force_unique=body["force_unique"],correction_json={"reason":body["reason"],"actor":user["id"],"at":db.now()})
        db.put(conn,db.contents,row);return row
@app.get("/api/events")
def events(topic_id:str="T001",user=Depends(current)):
    with db.engine.connect() as conn:return db.all_rows(conn,db.events,topic_id=topic_id)
@app.get("/api/events/{id}")
def event(id:str,user=Depends(current)):
    with db.engine.connect() as conn:
        e=required(conn,db.events,id);r=required(conn,db.runs,e["latest_run_id"])
        return {"event":e,"run_id":r["id"],"analysis":r["results"]["events"][id],"actions":db.all_rows(conn,db.actions,event_id=id),"drafts":db.all_rows(conn,db.drafts,event_id=id)}
@app.post("/api/events/{id}/investigations", status_code=202)
def create_investigation(id: str, body: dict, user=Depends(current)):
    if "event_id" in body and body["event_id"] != id:
        fail("SCOPE_MISMATCH", "请求事件与路径不一致")
    return investigations.create_investigation(user, {**body, "event_id": id})

@app.get("/api/events/{id}/investigations")
def list_investigations(id: str, limit: int = 20, user=Depends(current)):
    return investigations.list_investigations(user, id, limit=limit)

@app.get("/api/investigations/{id}")
def investigation_detail(id: str, user=Depends(current)):
    return investigation_adoption.investigation_detail(user, id)

@app.post("/api/investigations/{id}/adopt-draft")
def adopt_investigation_draft(id: str, body: dict | None = None, user=Depends(current)):
    if body:
        fail("INVALID_INPUT", "采纳请求只需提供路径中的研判标识")
    return investigation_adoption.adopt_draft(user, id)

@app.patch("/api/events/{id}")
def title(id:str,body:dict,user=Depends(current)):
    allow(user,"analyst")
    with db.engine.begin() as conn:
        e=required(conn,db.events,id)
        if body.get("title"):e["title"]=str(body["title"])[:100]
        db.put(conn,db.events,e)
        if body.get("note"):db.put(conn,db.actions,{"id":db.uid("ACT"),"event_id":id,"request_key":db.uid("note"),"type":"note","reason":body["note"],"run_id":e["latest_run_id"],"evidence_ids":[],"actor_id":user["id"],"created_at":db.now()})
        return e
@app.post("/api/events/{id}/actions")
def action(id:str,body:dict,user=Depends(current)):
    allowed_fields={"type","run_id","reason","evidence_ids","request_key","level","from_state","to_state"}
    if set(body)-allowed_fields or not body.get("request_key"):fail("INVALID_ACTION","动作字段或请求标识不合法")
    kind=body.get("type");allow(user,*(["analyst","pr"] if kind=="risk_review" else ["pr"]))
    if not body.get("reason","").strip():fail("REASON_REQUIRED","请说明理由")
    with db.engine.begin() as conn:
        e=required(conn,db.events,id);r=required(conn,db.runs,e["latest_run_id"])
        if body.get("run_id")!=r["id"]:fail("STALE_RUN","分析结果已更新，请刷新",409)
        ids=body.get("evidence_ids",[]);allowed={i["id"] for i in r["results"]["items"] if i.get("event_id")==id}
        if not set(ids)<=allowed:fail("INVALID_REF","来源不属于当前事件")
        key=user["id"]+":"+body.get("request_key","")
        prior=db.all_rows(conn,db.actions,request_key=key)
        if prior:
            if prior[0].get("payload_hash")!=db.digest({"event_id":id,**body}):fail("REQUEST_CONFLICT","同一动作标识对应不同内容",409)
            return prior[0]
        if kind=="risk_review":
            if body.get("level") not in ["S","A","B","C"] or not ids:fail("INVALID_REVIEW","复核需要等级和来源")
            r["results"]["events"][id]["risk"]["effective_level"]=body["level"]
            r["results"]["events"][id]["risk"]["review_reason"]=body["reason"]
            db.put(conn,db.runs,r)
            if body["level"] in ["S","A"]:
                e["risk_flag"]="alerting"
                h=r["results"]["events"][id]["hours"][-1]["hour"]
                found=db.all_rows(conn,db.alerts,event_id=id,bucket=h,rules_hash=r["rules_hash"])
                a=found[0] if found else {"id":db.uid("A"),"event_id":id,"bucket":h,"rules_hash":r["rules_hash"],"reasons":[]}
                a.update(run_id=r["id"],current_level=body["level"],peak_level=max([body["level"],a.get("peak_level",body["level"])],key=lambda v:{"C":1,"B":2,"A":3,"S":4}[v]),status="open",reasons=list(set(a["reasons"]+["人工高风险复核"])),updated_at=db.now())
                db.put(conn,db.alerts,a)
        elif kind=="disposition":
            transitions={"tracking":["verified","ignored"],"verified":["refuting","tracking","ignored"],"refuting":["verified","tracking"],"ignored":["tracking"]}
            if body.get("from_state")!=e["disposition"]:fail("STALE_STATE","处置状态已改变",409)
            if body.get("to_state") not in transitions[e["disposition"]]:fail("INVALID_TRANSITION","不允许该状态转移")
            if body["to_state"] in ["verified","refuting"] and not ids:fail("EVIDENCE_REQUIRED","核实/辟谣需要来源证据")
            e["disposition"]=body["to_state"]
        else:fail("INVALID_ACTION","未知动作")
        db.put(conn,db.events,e)
        return db.put(conn,db.actions,{"id":db.uid("ACT"),"event_id":id,"request_key":key,**{k:v for k,v in body.items() if k!="request_key"},"actor_id":user["id"],"payload_hash":db.digest({"event_id":id,**body}),"created_at":db.now()})
@app.get("/api/alerts")
def alerts(user=Depends(current)):
    allow(user,"analyst","pr","admin")
    with db.engine.connect() as conn:return sorted(db.all_rows(conn,db.alerts),key=lambda x:x.get("updated_at",""),reverse=True)
@app.post("/api/alerts/{id}/ack")
def ack(id:str,user=Depends(current)):
    allow(user,"analyst","pr")
    with db.engine.begin() as conn:
        a=required(conn,db.alerts,id);a.update(status="acknowledged",ack_by=user["id"],ack_at=db.now());db.put(conn,db.alerts,a);return a
@app.post("/api/events/{id}/drafts",status_code=202)
def draft(id:str,body:dict,user=Depends(current)):
    allow(user,"pr")
    with db.engine.begin() as conn:
        e=required(conn,db.events,id)
        p={"event_id":id,"run_id":e["latest_run_id"],"kind":"event"}
        p["frozen"]=freeze(conn,p)
        return enqueue(conn,"draft",p,body.get("request_key"),user)
@app.patch("/api/drafts/{id}")
def edit_draft(id:str,body:dict,user=Depends(current)):
    allow(user,"pr")
    with db.engine.begin() as conn:
        d=required(conn,db.drafts,id)
        if body.get("updated_at")!=d["updated_at"]:fail("STALE_DRAFT","草稿已改变",409)
        if "text" in body:
            if d.get("origin", {}).get("type") == "investigation":
                evidence_ids = []
                d.pop("reviewed_by", None)
                d.update(human_edited=True, provenance_note="原研判依据，人工新增文字需另行核实。")
            else:
                evidence_ids = list({i for p in d["body"]["paragraphs"] for i in p["evidence_ids"]})
            d["body"]["paragraphs"]=[{"text":str(body["text"])[:6000],"evidence_ids":evidence_ids}]
            d["review_status"]="draft"
        elif body.get("review"):d.update(review_status="reviewed",reviewed_by=user["id"])
        d["updated_at"]=db.now();db.put(conn,db.drafts,d);return d
@app.post("/api/reports",status_code=202)
def report(body:dict,user=Depends(current)):
    allow(user,"analyst")
    if body.get("kind") not in ["event","period"]:fail("REPORT_KIND","报告类型不正确")
    if body.get("investigation_id") is not None:
        return investigation_adoption.enqueue_report(user, body)
    with db.engine.begin() as conn:
        p={k:body.get(k) for k in ["kind","run_id","event_id"]}
        if p["kind"]=="period":p["event_id"]=None
        try:p["frozen"]=freeze(conn,p)
        except ValueError as exc:fail(str(exc),"报告范围不存在或没有来源证据")
        return enqueue(conn,"report",p,body.get("request_key"),user)
@app.get("/api/reports")
def reports(user=Depends(current)):
    with db.engine.connect() as conn:return [{k:v for k,v in r.items() if k!="frozen_input"} for r in db.all_rows(conn,db.reports)]
@app.get("/api/reports/{id}")
def report_detail(id:str,user=Depends(current)):
    with db.engine.connect() as conn:return required(conn,db.reports,id)
@app.post("/api/reports/{id}/review")
def report_review(id:str,user=Depends(current)):
    allow(user,"analyst")
    with db.engine.begin() as conn:
        r=required(conn,db.reports,id);r.update(review_status="reviewed",reviewed_by=user["id"]);db.put(conn,db.reports,r);return {"ok":True}
@app.post("/api/reports/{id}/exports",status_code=202)
def exports(id:str,body:dict,user=Depends(current)):
    allow(user,"analyst")
    if body.get("format") not in ["md","pdf"]:fail("FORMAT","只支持md/pdf")
    with db.engine.begin() as conn:
        r=required(conn,db.reports,id)
        if r["review_status"]!="reviewed":fail("REVIEW_REQUIRED","请先确认报告预览")
        return enqueue(conn,"export_pdf",{"report_id":id,"format":body["format"]},body.get("request_key"),user)
@app.get("/api/reports/{id}/files/{fmt}")
def download(id:str,fmt:str,user=Depends(current)):
    allow(user,"analyst")
    with db.engine.connect() as conn:
        r=required(conn,db.reports,id);f=r["exports"].get(fmt,{})
        if f.get("status")!="succeeded":fail("FILE_NOT_READY","文件尚未生成",404)
        path=Path(f["path"]).resolve()
        if not path.is_relative_to(db.RUNTIME/"exports") or not path.exists():fail("FILE_NOT_FOUND","文件不可用",404)
        return FileResponse(path,filename=id+"."+fmt,media_type="application/pdf" if fmt=="pdf" else "text/markdown")
dist=db.ROOT/"frontend"/"dist"
if dist.exists():app.mount("/",StaticFiles(directory=dist,html=True),name="frontend")
