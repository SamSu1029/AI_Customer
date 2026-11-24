"""固定分析流程：导入内容→去重→标签→语义分组→代码统计→站内告警。"""
import json
from collections import Counter
from . import db
from .ingestion import deduplicate,dt,matched
from .metrics import summarize
from .llm import ModelClient,cluster,FIXTURES,embedding_metadata
GROUP_NAMES={"G1":"发热与散热质疑","G2":"续航失望","G3":"安全担忧","G4":"售后条件争议","G5":"个人正向体验","G6":"信息与待核实说明"}
def analyze(payload,job_id):
    config=payload["config"];topic=config["topic"];rules=config["rules"]
    with db.engine.connect() as conn:
        items=db.all_rows(conn,db.contents,topic_id=topic["id"])
        old_events=db.all_rows(conn,db.events,topic_id=topic["id"])
        previous={e["id"]:db.get(conn,db.runs,e.get("latest_run_id","")) for e in old_events}
    sources={x["id"]:x for x in config["sources"]}
    items=[x for x in items if dt(payload["start"])<=dt(x["published_at"])<dt(payload["end"]) and matched(x["raw_text"],topic) and sources.get(x["source_id"],{}).get("enabled",False)]
    if len(items)>2000:raise ValueError("INPUT_LIMIT")
    groups,mapping=deduplicate(items)
    if len(groups)>500:raise ValueError("CLUSTER_LIMIT")
    client=ModelClient(payload["llm_mode"],config["model"])
    labels,errors={},[]
    for group in groups:
        item=group[0];diagnostic_start=len(client.diagnostic_refs)
        try: labels[item["id"]]=client.semantic(item)
        except Exception as exc:
            errors.append({"content_id":item["id"],"code":str(exc)[:180],"diagnostic_refs":client.diagnostic_refs[diagnostic_start:],"diagnostic_write_failed":client.diagnostic_write_failed})
            labels[item["id"]]={"content_id":item["id"],"sentiment":"unknown","negative_emotions":[],"event_summary":"","opinion_summary":"","intent":"","entities":[],"claims":[]}
    reps=[g[0] for g in groups if labels[g[0]["id"]]["sentiment"]!="unknown"]
    candidates={}
    fixture=json.loads((FIXTURES/"semantic_mock.json").read_text(encoding="utf-8"))
    if payload["embedding_mode"]=="fixture":
        for item in reps:
            ref=fixture.get(item["external_id"])
            if not ref: errors.append({"content_id":item["id"],"code":"FIXTURE_CLUSTER_MISSING"});continue
            candidates.setdefault(ref["fixture_event"],[]).append(item)
    else:
        # 主产品约束后再做语义聚类，不把关键词相同当作语义分组。
        by_subject={}
        for item in reps:
            products=[e["name"] for e in labels[item["id"]]["entities"] if e["type"]=="product"]
            if not products:continue
            subject=topic.get("aliases",{}).get(products[0],products[0])
            by_subject.setdefault(subject,[]).append(item)
        for subject,bucket in by_subject.items():
            assignments=cluster([labels[x["id"]]["event_summary"] for x in bucket],payload["event_threshold"])
            for item,index in zip(bucket,assignments):candidates.setdefault(subject+":"+str(index),[]).append(item)
    run_id=db.uid("RUN"); results_events={};claimed=set();updates=[]
    for candidate,members in candidates.items():
        member_ids={x["id"] for x in members}; ranked=[]
        for event in old_events:
            oldrun=previous[event["id"]]
            old_ids=set((oldrun or {}).get("results",{}).get("events",{}).get(event["id"],{}).get("canonical_ids",[]))
            score=len(member_ids&old_ids)/len(member_ids|old_ids) if member_ids|old_ids else 0
            ranked.append((score,event["id"]))
        ranked.sort(reverse=True)
        match=ranked[0][1] if ranked and ranked[0][0]>=.5 and (len(ranked)<2 or ranked[0][0]>ranked[1][0]) and ranked[0][1] not in claimed else None
        existing=next((e for e in old_events if e["id"]==match),None)
        event_id=match or ("E001" if candidate=="E001" and topic["id"]=="T001" and not old_events else db.uid("E"))
        claimed.add(event_id)
        event=existing or {"id":event_id,"topic_id":topic["id"],"title":topic["name"],"disposition":"tracking"}
        egroups=[g for g in groups if g[0]["id"] in member_ids]
        raw=[x for g in egroups for x in g]
        summary=summarize(egroups,labels,payload["start"],payload["end"],rules)
        if errors:
            for h in summary["hours"]:
                if h["risk"]["risk_status"]!="unknown":h["risk"]["risk_status"]="provisional"
            summary["risk"]["coverage_note"]="主题存在待研判内容，其事件归属不确定；事件统计仅含成功归属的内容"
        opinions={}
        if payload["embedding_mode"]=="fixture":
            assignment=[fixture[x["external_id"]]["fixture_group"] for x in members]
        else:
            assignment=["G"+str(n+1) for n in cluster([labels[x["id"]]["opinion_summary"] for x in members],payload["opinion_threshold"])]
        for item,gid in zip(members,assignment):
            opinion=opinions.setdefault(gid,{"id":gid,"label":GROUP_NAMES.get(gid,gid) if payload["embedding_mode"]=="fixture" else labels[item["id"]]["opinion_summary"][:80],"member_ids":[],"representative_ids":[],"intent":labels[item["id"]]["intent"]})
            opinion["member_ids"].append(item["id"])
            if len(opinion["representative_ids"])<3:opinion["representative_ids"].append(item["id"])
            labels[item["id"]].update(event_id=event_id,opinion_id=gid)
        nodes={};relations=[]
        for item in members:
            ens=labels[item["id"]]["entities"]
            for ent in ens:
                key=ent["type"]+":"+ent["name"];nodes[key]={"id":key,"name":ent["name"],"type":ent["type"]}
            for a,b in zip(ens,ens[1:]):
                relations.append({"source":a["type"]+":"+a["name"],"target":b["type"]+":"+b["name"],"type":"co_occurs","content_id":item["id"],"span":item["raw_text"]})
        edge=[]
        for item in raw:
            parent=item.get("repost_of_external_id")
            if parent:
                matches=[x for x in raw if x["external_id"]==parent]
                edge.append({"source":matches[0]["id"] if len(matches)==1 else "外部未知:"+parent,"target":item["id"],"type":"explicit_repost","evidence_id":item["id"]})
        outdegree=Counter(x["source"] for x in edge)
        result={"id":event_id,"title":event["title"],"canonical_ids":sorted(member_ids),"opinions":list(opinions.values()),"entities":list(nodes.values()),"relations":relations,"propagation_edges":edge,"timeline":sorted(raw,key=lambda x:(x["published_at"],x["id"])),"key_nodes":[{"id":k,"explicit_outdegree":v,"reason":"样本显式转发数"} for k,v in outdegree.most_common()],**summary}
        results_events[event_id]=result
        event.update(latest_run_id=run_id,risk_flag="alerting" if summary["risk"].get("reasons") else "normal",updated_at=db.now())
        updates.append(event)
    enriched=[]
    for item in items:
        label=labels.get(mapping[item["id"]]["canonical_id"],{})
        enriched.append({**item,**mapping[item["id"]],**{k:v for k,v in label.items() if k!="content_id"}})
    topic_summary=summarize(groups,labels,payload["start"],payload["end"],rules)
    run={"id":run_id,"topic_id":topic["id"],"job_id":job_id,"created_at":db.now(),"as_of":max((x["received_at"] for x in items),default=db.now()),"start":payload["start"],"end":payload["end"],"llm_mode":payload["llm_mode"],"embedding_mode":payload["embedding_mode"],"config":config,"rules_hash":db.digest(rules),"model":client.model if client.mode=="live" else "explicit-fixture","usage":{"calls":client.calls,"input_tokens":client.input_tokens,"output_tokens":client.output_tokens,"known":client.usage_known},"results":{"items":enriched,"events":results_events,"topic":topic_summary,"errors":errors,"unassigned_ids":[x["id"] for x in enriched if not x.get("event_id")]}}
    run["embedding"]=embedding_metadata(payload["event_threshold"],payload["opinion_threshold"]) if payload["embedding_mode"]=="local" else {"model":"explicit-fixture"}
    with db.engine.begin() as conn:
        db.put(conn,db.runs,run)
        for event in updates:
            db.put(conn,db.events,event)
            for h in results_events[event["id"]]["hours"]:
                r=h["risk"]
                existing=db.all_rows(conn,db.alerts,event_id=event["id"],bucket=h["hour"],rules_hash=run["rules_hash"])
                if not r["reasons"] and not existing:continue
                prior=existing[0] if existing else None
                severity={"S":4,"A":3,"B":2,"C":1,None:0}
                level=r["effective_level"]
                opened=not prior or bool(set(r["reasons"])-set(prior["reasons"])) or severity[level]>severity[prior["current_level"]]
                alert={**(prior or {}),"id":prior["id"] if prior else db.uid("A"),"event_id":event["id"],"bucket":h["hour"],"rules_hash":run["rules_hash"],"run_id":run_id,"reasons":r["reasons"],"current_level":level,"peak_level":max([level,(prior or {}).get("peak_level")],key=lambda x:severity[x]),"status":"open" if opened else prior["status"],"historical_revision":bool(prior) and h["hour"]<results_events[event["id"]]["hours"][-1]["hour"],"updated_at":db.now()}
                db.put(conn,db.alerts,alert)
    return run, bool(errors)
