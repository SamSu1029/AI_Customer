"""保留全部原始来源，重复只影响独立内容统计，不判定账号身份。"""
import re, html, unicodedata
from collections import Counter
from datetime import datetime, timezone
from . import db
from .schemas import InputItem
def dt(value):
    return datetime.fromisoformat(value.replace("Z","+00:00")).astimezone(timezone.utc)
def clean(text):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>", "", unicodedata.normalize("NFKC", text)))).strip()
def simhash(text):
    tokens = Counter(text[i:i+2] for i in range(max(len(text)-1,0)))
    scores = [0]*64
    for token, weight in tokens.items():
        hashed = int(db.digest(token)[:16],16)
        for i in range(64): scores[i] += weight if (hashed>>i)&1 else -weight
    return sum(1<<i for i,score in enumerate(scores) if score>=0)
def matched(text, topic):
    text = unicodedata.normalize("NFKC",text).casefold()
    return topic["active"] and any(w.casefold() in text for w in topic["include_any"]) and not any(w.casefold() in text for w in topic["exclude_any"])
def import_rows(conn, payload, job_id):
    topic = payload["config"]["topic"]
    sources = {x["id"]:x for x in payload["config"]["sources"]}
    records, counts = [], dict(accepted=0,invalid=0,filtered=0,inserted=0,updated=0,unchanged=0)
    for line, raw in enumerate(payload["rows"],1):
        entry={"line":line,"input":raw}
        try:
            item = InputItem.model_validate(raw).model_dump(mode="json")
            for field in ["published_at","received_at","observed_at"]: item[field]=dt(item[field]).isoformat()
            src=sources.get(item["source_id"])
            if not src or src["type"] != item["source_type"]: raise ValueError("信源ID和类型不匹配")
            if not src["enabled"] or not matched(item["raw_text"],topic):
                entry.update(status="filtered",reason="通道关闭或主题未命中"); counts["filtered"]+=1
            else:
                found=db.all_rows(conn,db.contents,topic_id=topic["id"],source_id=item["source_id"],external_id=item["external_id"])
                old=found[0] if found else None
                if old and old["raw_text"] != item["raw_text"]: raise ValueError("CONTENT_CONFLICT: 同一外部ID正文不同")
                if not old and db.get(conn,db.contents,item["id"]): raise ValueError("CONTENT_ID_CONFLICT: 内容ID已被其他主题/来源使用")
                if old:
                    item=old
                    latest=InputItem.model_validate(raw).model_dump(mode="json")
                    if dt(latest["observed_at"])>dt(old["observed_at"]):
                        item={**old,**{k:latest[k] for k in ["likes","comments","shares","observed_at"]}}
                        db.put(conn,db.contents,item); counts["updated"]+=1
                    else: counts["unchanged"]+=1
                else:
                    item.update(topic_id=topic["id"],clean_text=clean(item["raw_text"]),force_unique=False,correction_json={})
                    item["text_hash"]=db.digest(item["clean_text"]); item["simhash64"]=str(simhash(item["clean_text"]))
                    db.put(conn,db.contents,item); counts["inserted"]+=1
                entry.update(status="accepted",content_id=item["id"]);counts["accepted"]+=1
        except Exception as exc:
            entry.update(status="invalid",reason=str(exc)[:500]);counts["invalid"]+=1
        records.append(entry)
    batch={"id":"B"+job_id,"topic_id":topic["id"],"counts":counts,"rows":records,"created_at":db.now(),"file_hash":db.digest(payload["rows"])}
    db.put(conn,db.batches,batch)
    return batch
def deduplicate(items):
    groups, mapping = [], {}
    for item in sorted(items,key=lambda x:(dt(x["published_at"]),x["id"])):
        best=None
        if not item.get("force_unique"):
            for group in groups:
                rep=group[0]
                if rep.get("force_unique") or abs((dt(item["published_at"])-dt(rep["published_at"])).total_seconds())>48*3600: continue
                exact=item["text_hash"]==rep["text_hash"]
                distance=(int(item["simhash64"])^int(rep["simhash64"])).bit_count()
                ratio=min(len(item["clean_text"]),len(rep["clean_text"]))/max(len(item["clean_text"]),len(rep["clean_text"]),1)
                near=min(len(item["clean_text"]),len(rep["clean_text"]))>=20 and distance<=3 and ratio>=.8
                if exact or near:
                    candidate=(distance,rep["id"],group,"exact" if exact else "near")
                    if best is None or candidate[:2]<best[:2]: best=candidate
        if best:
            distance, canonical_id, group,reason=best;group.append(item)
        else:
            group=[item];groups.append(group);canonical_id=item["id"];distance=0;reason="unique"
        mapping[item["id"]]={"canonical_id":canonical_id,"dedup_distance":distance,"dedup_reason":reason}
    return groups,mapping
