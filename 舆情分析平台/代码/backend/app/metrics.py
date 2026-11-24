"""统计数字完全由代码计算；模型不参与算数或判定风险阈值。"""
from datetime import timedelta
from .ingestion import dt
def bucket(value):
    return dt(value).replace(minute=0,second=0,microsecond=0).isoformat()
def measure(groups, labels, start, end):
    left,right=dt(start),dt(end)
    raw=[x for g in groups for x in g if left<=dt(x["published_at"])<right]
    selected=[g for g in groups if left<=dt(g[0]["published_at"])<right]
    counts={"positive":0,"neutral":0,"negative":0,"unknown":0}
    interaction=0;missing=0
    for group in selected:
        counts[labels.get(group[0]["id"],{}).get("sentiment","unknown")]+=1
        totals=[]
        for item in group:
            if any(item.get(k) is None for k in ["likes","comments","shares"]): missing+=1
            totals.append(sum(item.get(k) or 0 for k in ["likes","comments","shares"]))
        interaction+=max(totals,default=0)
    known=sum(counts[k] for k in ["positive","neutral","negative"])
    return {"raw":len(raw),"unique":len(selected),**counts,"known":known,"negative_rate":counts["negative"]/known if known else None,"coverage":known/len(selected) if selected else None,"interaction_proxy":interaction,"missing_interactions":missing}
def risk(current, previous, raw, rules):
    cur,prev=current["negative"],previous["negative"]
    growth=(cur-prev)/prev if prev else (None if cur else 0)
    K=max((x["influence_weight"] for x in raw),default=0)
    hits=[{"content_id":x["id"],"word":word,"span":x["raw_text"]} for x in raw for word in rules["sensitive_words"] if word in x["raw_text"]]
    parts={"G":min(max((cur-prev)/max(prev,1),0)/3,1),"I":min(current["interaction_proxy"]/rules["interaction_scale"],1),"K":K,"H":int(bool(hits)),"P":current["negative_rate"] or 0}
    score=100*sum(weight*parts[key] for weight,key in zip(rules["weights"],["G","I","K","H","P"]))
    level="S" if score>=rules["levels"][0] else "A" if score>=rules["levels"][1] else "B" if score>=rules["levels"][2] else "C"
    reasons=[]
    if current["unique"]:
        if level in ["S","A"]: reasons.append("高风险等级")
        if cur>=rules["min_negative"] and prev>0 and growth>rules["growth_threshold"]: reasons.append("负向小时增幅")
        if cur>=rules["min_negative"] and prev==0: reasons.append("新增负向聚集")
        if hits: reasons.append("高危词待核实")
        if K>=rules["high_weight"]: reasons.append("高权重模拟账号")
    return {"score":round(score,6) if current["unique"] else None,"auto_level":level if current["unique"] else None,"effective_level":level if current["unique"] else None,"components":parts,"growth":growth,"growth_label":"新增负向" if prev==0 and cur>0 else None,"risk_status":"unknown" if not current["unique"] else "provisional" if current["unknown"] or current["missing_interactions"] else "complete","reasons":reasons,"sensitive_hits":hits}
def summarize(groups, labels, start, end, rules):
    observed=max((dt(x["received_at"]) for g in groups for x in g),default=dt(end))
    cursor=dt(start).replace(minute=0,second=0,microsecond=0);stop=dt(end)
    hours=[]
    while cursor<stop:
        following=cursor+timedelta(hours=1)
        a=max(cursor,dt(start)).isoformat(); b=min(following,stop).isoformat()
        m=measure(groups,labels,a,b)
        prev=measure(groups,labels,(cursor-timedelta(hours=1)).isoformat(),cursor.isoformat())
        raw=[x for g in groups for x in g if dt(a)<=dt(x["published_at"])<dt(b)]
        r=risk(m,prev,raw,rules)
        if dt(a)!=cursor or dt(b)!=following or observed<following:
            if r["risk_status"]!="unknown": r["risk_status"]="provisional"
        hours.append({"hour":cursor.isoformat(),**m,"risk":r})
        cursor=following
    return {"period":measure(groups,labels,start,end),"hours":hours,"risk":hours[-1]["risk"] if hours else {}}
