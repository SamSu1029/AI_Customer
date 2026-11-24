"""13张业务表；分析与研判产物保存在受校验的JSON中。"""
import os, json, hashlib, secrets
from pathlib import Path
from datetime import datetime, timezone
from sqlalchemy import create_engine, MetaData, Table, Column, String, JSON, UniqueConstraint, select, event
ROOT = Path(__file__).resolve().parents[2]
RUNTIME = Path(os.getenv("OPINION_RUNTIME", str(ROOT / "runtime"))).resolve()
RUNTIME.mkdir(parents=True, exist_ok=True)
engine = create_engine("sqlite:///" + str(RUNTIME / "opinion.db"), connect_args={"check_same_thread": False, "timeout": 15})
@event.listens_for(engine, "connect")
def sqlite_setup(conn, _):
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
meta = MetaData()
def table(name, *columns, constraints=()):
    return Table(name, meta, Column("id", String, primary_key=True), *[Column(c, String, index=True) for c in columns], Column("data", JSON, nullable=False), *constraints)
users = table("app_user", "username", constraints=(UniqueConstraint("username"),))
topics = table("topic")
settings = table("system_config")
batches = table("import_batch", "topic_id")
contents = table("content_item", "topic_id", "source_id", "external_id", constraints=(UniqueConstraint("topic_id", "source_id", "external_id"),))
runs = table("analysis_run", "topic_id", "job_id")
events = table("event", "topic_id")
actions = table("event_action", "event_id", "request_key", constraints=(UniqueConstraint("request_key"),))
alerts = table("alert", "event_id", "bucket", "rules_hash", constraints=(UniqueConstraint("event_id", "bucket", "rules_hash"),))
drafts = table("response_draft", "event_id", "job_id", constraints=(UniqueConstraint("job_id"),))
reports = table("report", "topic_id", "job_id", constraints=(UniqueConstraint("job_id"),))
jobs = table("job", "status", "request_key", constraints=(UniqueConstraint("request_key"),))
# 研判保存冻结依据、执行记录和预算，执行状态只由关联的job维护。
investigations = table("investigation", "job_id", "event_id", "run_id", "created_by", constraints=(UniqueConstraint("job_id"),))
def now():
    return datetime.now(timezone.utc).isoformat()
def uid(prefix):
    return prefix + secrets.token_hex(6)
def digest(value):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()
def unpack(row):
    if row is None: return None
    row = dict(row)
    return {**row.pop("data"), **row}
def get(conn, tbl, item_id):
    return unpack(conn.execute(select(tbl).where(tbl.c.id == item_id)).mappings().first())
def all_rows(conn, tbl, **filters):
    query = select(tbl)
    for key, value in filters.items(): query = query.where(tbl.c[key] == value)
    return [unpack(r) for r in conn.execute(query).mappings()]
def put(conn, tbl, item):
    item = dict(item)
    values = {c.name: item.pop(c.name) for c in tbl.columns if c.name != "data" and c.name in item}
    values["data"] = item
    if get(conn, tbl, values["id"]):
        conn.execute(tbl.update().where(tbl.c.id == values["id"]).values(**values))
    else:
        conn.execute(tbl.insert().values(**values))
    return {**item, **{k:v for k,v in values.items() if k != "data"}}
def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + ":" + hashlib.scrypt(password.encode(), salt=salt.encode(), n=16384, r=8, p=1).hex()
def password_ok(password, encoded):
    return secrets.compare_digest(password_hash(password, encoded.split(":")[0]), encoded)
DEFAULT_RULES = {"name":"demo-v1","proposal":"DEMO_PROPOSAL","weights":[0.30,0.25,0.20,0.15,0.10],"levels":[80,60,35],"growth_threshold":1.0,"min_negative":3,"interaction_scale":100,"high_weight":0.8,"sensitive_words":["起火"],"station_enabled":True}
def init_db():
    meta.create_all(engine)
    with engine.begin() as conn:
        if not get(conn, settings, "1"):
            put(conn, settings, {"id":"1","sources":[{"id":i,"name":n,"type":t,"enabled":True} for i,n,t in [("SOC","模拟社交","social"),("NEWS","模拟新闻","news"),("FORUM","模拟论坛","forum"),("VIDEO","模拟短视频","short_video")]],"rules":DEFAULT_RULES,"model":{"max_calls":40,"max_input_tokens":80000,"max_output_tokens":20000},"updated_at":now(),"updated_by":"seed"})
        if not get(conn, topics, "T001"):
            put(conn, topics, {"id":"T001","name":"澄星 X1 发布质量争议","include_any":["澄星"],"exclude_any":["招聘"],"active":True,"aliases":{"澄星 X1":"澄星 X1","澄星X1":"澄星 X1"},"updated_at":now()})
        for role in ["analyst","pr","admin"]:
            if not get(conn, users, role):
                put(conn, users, {"id":role,"username":role,"password_hash":password_hash("Demo2026!"),"role":role,"enabled":True,"session_token_hash":None,"session_expires_at":None})
