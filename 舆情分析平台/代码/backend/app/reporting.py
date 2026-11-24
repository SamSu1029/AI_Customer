"""报告先冻结数据，再渲染两种文件；模型只写带引用的建议文本。"""
import json,html,os,hashlib
from datetime import timezone,timedelta
from .ingestion import dt
def local_time(value):
    return dt(value).astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
from pathlib import Path
from . import db
from .agent_tools import metric_catalog
from .llm import ModelClient
def freeze(conn,payload):
    run=db.get(conn,db.runs,payload["run_id"])
    if not run:raise ValueError("RUN_NOT_FOUND")
    event_id=payload.get("event_id")
    if payload.get("kind")=="event" and event_id not in run["results"]["events"]:raise ValueError("EVENT_NOT_IN_RUN")
    result=run["results"]["events"].get(event_id) if event_id else run["results"]["topic"]
    evidence=[x for x in run["results"]["items"] if not event_id or x.get("event_id")==event_id]
    if not evidence:raise ValueError("NO_EVIDENCE")
    # 复制JSON，之后不再读取实时内容拼报告。
    return json.loads(json.dumps({"topic_id":run["topic_id"],"title":result.get("title","周期舆情简报"),"run_id":run["id"],"as_of":run["as_of"],"start":run["start"],"end":run["end"],"config":run["config"],"llm_mode":run["llm_mode"],"embedding_mode":run["embedding_mode"],"statistics":result,"topic_period":run["results"]["topic"]["period"],"unassigned_ids":run["results"]["unassigned_ids"],"evidence":evidence,"actions":db.all_rows(conn,db.actions,event_id=event_id) if event_id else [a for a in db.all_rows(conn,db.actions) if a["event_id"] in run["results"]["events"]]},ensure_ascii=False))


def result_references(result, field):
    """按正文引用出现的顺序去重，包含结果级和全部段落级引用。"""
    references = (
        ref for item in [result, *result["answer_sections"]] for ref in item[field]
    )
    return list({tuple(sorted(ref.items())): ref for ref in references}.values())


def evidence_records(snapshot, source_ids):
    return [{
        key: item[key] for key in (
            "id", "source_id", "external_id", "source_type", "published_at", "content_type",
            "extraction_origin", "canonical_id", "raw_hash", "raw_text",
        ) if key in item
    } for item in snapshot["evidence"] if item["id"] in source_ids]


def resolve_metrics(snapshot, references):
    catalog = metric_catalog(snapshot)
    return {ref: catalog[ref] for ref in references if ref in catalog}


def investigation_paragraphs(result, snapshot):
    """将最终段落转成草稿和报告共用的结构，指标只读取快照代码值。"""
    values = resolve_metrics(snapshot, (ref["metric_ref"] for ref in result_references(result, "metric_refs")))
    return [{
        **section,
        "evidence_ids": list(dict.fromkeys(ref["source_id"] for ref in section["evidence_refs"])),
        "metric_values": {
            key: values[key] for ref in section["metric_refs"] if (key := ref["metric_ref"]) in values
        },
    } for section in result["answer_sections"]]


ZERO_USAGE = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "known": True}
_NATURE_LABELS = {"source_statement": "来源陈述", "assessment": "判断", "suggestion": "建议"}


def _one_line(value):
    return " ".join(value.splitlines())


def _metric_text(values):
    return "、".join(
        f"{key}={'无法计算' if value is None else json.dumps(value, ensure_ascii=False)}"
        for key, value in values.items()
    )


def _append_agent_sections(lines, body, *kinds):
    for paragraph in body["paragraphs"]:
        if paragraph["kind"] not in kinds:
            continue
        sources = f' · 来源 [{", ".join(paragraph["evidence_ids"])}]' if paragraph["evidence_ids"] else ""
        metrics = f' · 代码指标 {_metric_text(paragraph["metric_values"])}' if paragraph["metric_values"] else ""
        lines.append(f'- 研判{_NATURE_LABELS[paragraph["nature"]]}：{_one_line(paragraph["text"])}{sources}{metrics}')


def _append_investigation_header(lines, origin):
    usage = origin["investigation_usage"]
    known = "已确认" if usage["known"] else "含未知预留"
    lines.extend([
        f'采用研判 {origin["investigation_id"]} · {origin["scenario"]} · {origin["availability"]}',
        f'研判问题：{_one_line(origin["question"])}',
        f'研判冻结于 {local_time(origin["frozen_at"])}（北京时间）',
        f'Agent 模式 {origin["agent_mode"]} · 实际模型 {"、".join(origin["agent_models"]) or "未记录"}',
        f'本次报告排版 0 次调用；关联研判历史用量 {usage["calls"]} 次，输入 {usage["input_tokens"]} / 输出 {usage["output_tokens"]} token（{known}）。',
    ])


def _append_investigation_evidence(lines, origin):
    for ref in origin["evidence_refs"]:
        lines.append(f'- 研判引文 [{ref["source_id"]}]（SHA-256 {ref["raw_hash"]}）：{ref["quote"]}')
    if origin["metric_values"]:
        lines.append("研判引用的代码指标：" + _metric_text(origin["metric_values"]))
    for key, label in (("unknowns", "待核实"), ("limitations", "研判限制")):
        lines.extend(f'- {label}：{_one_line(note)}' for note in origin[key])
    stop = origin["stop_reason"]
    if stop:
        lines.append(f'研判停止原因：{stop["code"]} / {_one_line(stop["message"])}')
    if origin["result_stop_reason"]:
        lines.append(f'研判结果说明：{_one_line(origin["result_stop_reason"])}')


def make_report(payload,job_id):
    frozen=payload["frozen"]
    selected = payload.get("investigation")
    if selected:
        origin = selected["origin"]
        narrative = {"paragraphs": investigation_paragraphs(selected["result"], frozen)}
        usage = dict(ZERO_USAGE)
        model = origin["agent_model"]
    else:
        client=ModelClient(frozen["llm_mode"],frozen["config"]["model"])
        narrative=client.narrative(frozen["evidence"])
        usage = {"calls":client.calls,"input_tokens":client.input_tokens,"output_tokens":client.output_tokens,"known":client.usage_known}
        model = client.model if client.mode=="live" else "explicit-fixture"
    p=frozen["statistics"]["period"];risk=frozen["statistics"]["risk"]
    rate="无法计算" if p["negative_rate"] is None else f'{p["negative_rate"]:.2%}'
    lines=[f'# {frozen["title"]}',"",f'模拟数据 · {frozen["llm_mode"]} / {frozen["embedding_mode"]}',f'运行 {frozen["run_id"]}；截至 {local_time(frozen["as_of"])}（北京时间）',"","## 事件基本信息",f'监测周期：{local_time(frozen["start"])} 至 {local_time(frozen["end"])}（北京时间）',f'样本内原始声量 {p["raw"]}；去重内容 {p["unique"]}；负面率 {rate}；未知 {p["unknown"]}。',"覆盖信源："+ "、".join(sorted({x["source_type"] for x in frozen["evidence"]})),"","## 传播态势分析","最早记录仅代表样本内最早观测；相似与时间先后不证明传播因果。"]
    for h in frozen["statistics"]["hours"]:lines.append(f'- {local_time(h["hour"])}：原始 {h["raw"]} / 去重 {h["unique"]} / 负向 {h["negative"]}')
    coverage="无法计算" if p["coverage"] is None else f'{p["coverage"]:.2%}'
    lines.insert(lines.index("覆盖信源："+ "、".join(sorted({x["source_type"] for x in frozen["evidence"]}))),f'语义覆盖率 {coverage}；统计范围为本报告证据集合。')
    tp=frozen.get("topic_period",p)
    topic_coverage="无法计算" if tp["coverage"] is None else f'{tp["coverage"]:.2%}'
    lines.insert(lines.index("## 传播态势分析"),f'主题全部样本：原始 {tp["raw"]} / 去重 {tp["unique"]} / 待研判 {tp["unknown"]} / 语义覆盖率 {topic_coverage}；未归属记录 {", ".join(frozen.get("unassigned_ids",[])) or "无"}。')
    if selected:
        header = []
        _append_investigation_header(header, origin)
        section_start = lines.index("## 传播态势分析")
        lines[section_start:section_start] = [*header, ""]
    timeline=sorted(frozen["evidence"],key=lambda x:(dt(x["published_at"]),x["id"]))
    if timeline:lines.append(f'- 样本内最早观测：{local_time(timeline[0]["published_at"])}，来源 [{timeline[0]["id"]}]。')
    peak=max(frozen["statistics"]["hours"],key=lambda h:h["unique"],default=None)
    if peak:lines.append(f'- 去重声量峰值：{local_time(peak["hour"])}，{peak["unique"]}条。')
    for node in frozen["statistics"].get("key_nodes",[]):lines.append(f'- 显式传播节点 [{node["id"]}]：样本内转发 {node["explicit_outdegree"]}；不推断真实全网首发。')
    if selected:_append_agent_sections(lines, narrative, "propagation")
    lines+=["","## 舆论焦点与观点矩阵"]
    opinions=frozen["statistics"].get("opinions",[])
    if not opinions:
        # 周期报告保留各条代表观点，不伪造全局语义合簇。
        opinions=[{"label":x.get("opinion_summary","待研判"),"member_ids":[x["id"]],"representative_ids":[x["id"]]} for x in frozen["evidence"] if x["id"]==x["canonical_id"]]
    for o in opinions:lines.append(f'- {o["label"]}：独立内容 {len(o["member_ids"])}；诉求 {o.get("intent","见来源原文")}；来源 [{", ".join(o["representative_ids"])}]')
    if selected:_append_agent_sections(lines, narrative, "focus")
    lines+=["","## 风险研判结论",f'最后时段自动烈度 {risk.get("score")}；自动等级 {risk.get("auto_level")}；状态 {risk.get("risk_status")}。规则为 DEMO_PROPOSAL，不是行业标准。',"敏感词只表明需要核实，不构成事故证据。"]
    lines.append("风险分量："+ "、".join(f"{k}={v:.3f}" for k,v in risk.get("components",{}).items()) + f'；当前有效等级 {risk.get("effective_level")}。')
    if risk.get("coverage_note"):lines.append(risk["coverage_note"])
    for action in frozen["actions"]:lines.append(f'- 人工记录：{action["type"]} / {action.get("level", action.get("to_state", ""))} / {action.get("reason","")} / {action["actor_id"]} / 来源 {action.get("evidence_ids",[])}')
    if selected:_append_agent_sections(lines, narrative, "assessment")
    lines+=["","## 应对与处置建议"]
    if selected:
        if not any(para["kind"] == "response" for para in narrative["paragraphs"]):
            lines.append("本次研判未形成回应建议。")
        _append_agent_sections(lines, narrative, "response", "action")
    else:
        for para in narrative["paragraphs"]:lines.append(para["text"]+" ["+", ".join(para["evidence_ids"])+"]")
    lines+=["建议分工（模板建议，需人工确认）：产品人员核实温度与续航的可复现条件；售后人员统一服务条件；公关人员区分用户反馈与已证实事实，再审核对外口径。后续监测新增负向、疑似安全反馈和已核实进展，不承诺尚未完成的修复。"]
    lines+=["","## 来源与覆盖限制","所有来源为虚构样本；OCR/ASR文本为人工编写，未执行识别。回应仅供人工复核，不自动发布。"]
    for item in frozen["evidence"]:lines.append(f'- [{item["id"]}] {item["source_id"]}/{item["external_id"]} {item["published_at"]}：{item["raw_text"]}')
    if selected:_append_investigation_evidence(lines, origin)
    return {"id":"R"+job_id,"job_id":job_id,"topic_id":frozen["topic_id"],"event_id":payload.get("event_id"),"kind":payload["kind"],"run_id":frozen["run_id"],"frozen_input":frozen,"body":narrative,"markdown":"\n".join(lines),"review_status":"draft","exports":{},"created_at":db.now(),"model":model,"usage":usage, **({"origin": origin} if selected else {})}
def to_html(report):
    parts=[]
    for line in report["markdown"].splitlines():
        text=html.escape(line)
        if line.startswith("# "):parts.append("<h1>"+text[2:]+"</h1>")
        elif line.startswith("## "):parts.append("<h2>"+text[3:]+"</h2>")
        elif line:parts.append("<p>"+text+"</p>")
    # 简单静态SVG，数据来自冻结报告，PDF不依赖网络和前端运行。
    hours=report["frozen_input"]["statistics"]["hours"];maximum=max([h["unique"] for h in hours]+[1])
    points=" ".join(f'{30+i*500/max(len(hours)-1,1)},{150-h["unique"]/maximum*110}' for i,h in enumerate(hours))
    chart=f'<svg aria-label="独立内容趋势" viewBox="0 0 560 180" xmlns="http://www.w3.org/2000/svg"><path d="M30 20V150H540" stroke="#b6c5d1" fill="none"/><polyline points="{points}" stroke="#167d91" stroke-width="3" fill="none"/><text x="30" y="15" font-size="12" fill="#476679">样本内独立内容（条）</text><text x="30" y="175" font-size="11">{local_time(hours[0]["hour"])[11:] if hours else ""}</text><text x="500" y="175" font-size="11">{local_time(hours[-1]["hour"])[11:] if hours else ""}</text><text x="8" y="40" font-size="11">{maximum}</text><text x="12" y="150" font-size="11">0</text></svg>'
    return '<!doctype html><html lang="zh-CN"><meta charset="UTF-8"><style>@page{size:A4;margin:18mm}body{font:12px "Microsoft YaHei","Noto Sans CJK SC",sans-serif;color:#173247;line-height:1.7}h1{font-size:24px;color:#143b52}h2{font-size:17px;border-bottom:1px solid #ccdce4;break-after:avoid}p{overflow-wrap:anywhere;margin:7px 0}svg{height:140px;width:100%;break-inside:avoid}</style><body>'+chart+"".join(parts)+"</body></html>"
def export_report(report,fmt):
    directory=db.RUNTIME/"exports";directory.mkdir(exist_ok=True)
    path=directory/(report["id"]+"."+fmt)
    if fmt=="md":path.write_text(report["markdown"],encoding="utf-8")
    elif fmt=="pdf":
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            options={"headless":True}
            if os.getenv("OPINION_CHROMIUM_PATH"):options["executable_path"]=os.environ["OPINION_CHROMIUM_PATH"]
            browser=p.chromium.launch(**options)
            page=browser.new_page()
            page.route("**/*",lambda route:route.abort())
            page.set_content(to_html(report),wait_until="load")
            page.evaluate("document.fonts.ready")
            page.pdf(path=str(path),format="A4",print_background=True,margin={"top":"18mm","bottom":"18mm","left":"18mm","right":"18mm"})
            browser.close()
    else:raise ValueError("INVALID_FORMAT")
    return {"status":"succeeded","path":str(path),"sha256":hashlib.sha256(path.read_bytes()).hexdigest(),"created_at":db.now()}
