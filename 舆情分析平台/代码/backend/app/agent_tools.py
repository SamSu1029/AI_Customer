"""六个快照读取工具。没有DB查询、联网、文件读写或指标重算。"""
from copy import deepcopy
from hashlib import sha256
import json

from .agent_budget import InvestigationError
from .agent_schemas import AgentDecision

TOOLS_VERSION = "agent-tools-v2"
ALL_TOOLS = frozenset({"read_metrics", "read_analysis", "find_evidence",
                       "read_sources", "read_duplicates", "read_actions"})
ROLE_TOOLS = {"analyst": ALL_TOOLS, "verifier": ALL_TOOLS,
              "responder": frozenset({"read_sources", "read_duplicates", "read_actions", "read_metrics"})}
PERIOD_FIELDS = ("raw", "unique", "positive", "neutral", "negative", "unknown", "known",
                 "negative_rate", "coverage", "interaction_proxy", "missing_interactions")
RISK_FIELDS = ("score", "auto_level", "effective_level", "growth", "risk_status", "growth_label")
COMPONENT_FIELDS = ("G", "I", "K", "H", "P")
TOOL_DESCRIPTIONS = {
    "read_metrics": "scope=period/hour/risk，读取代码统计；metric_ref的值不由模型重算。",
    "read_analysis": "kind=opinions/entities/timeline/explicit_links；派生候选不是原始证据。timeline的id/source_id为资料编号，channel_id为渠道编号。",
    "find_evidence": "keywords(OR)或opinion_id二选一，page从1开始，page_size最多10。只返回匹配片段；id/source_id为引用资料编号，channel_id为渠道编号。",
    "read_sources": "source_ids最多5个；读取原文、raw_hash、模拟标志；复核引用必须使用本工具。返回id=source_id为引用资料编号，channel_id仅为渠道编号。",
    "read_duplicates": "source_id读取快照canonical及组成员，重复量不能当作独立来源数。返回id/source_id为引用资料编号，channel_id为渠道编号。",
    "read_actions": "无参数，读取冻结人工记录及处置；不证明外部事实。",
}


def raw_hash(text):
    return sha256(text.encode("utf-8")).hexdigest()


def source_map(snapshot):
    return {item["id"]: item for item in snapshot["evidence"]}


def _source(sources, identifier):
    if identifier not in sources:
        raise InvestigationError("INVALID_REF", "来源不属于本次事件快照")
    item = sources[identifier]
    if item.get("raw_hash") != raw_hash(item["raw_text"]):
        raise InvestigationError("INVALID_REF", "快照原文与hash不一致")
    return item


def _source_record(item, *, full=False):
    """工具引用统一使用资料id；原库source_id仅投影为channel_id，不修改输入。"""
    record = {key: deepcopy(item[key]) for key in (
        "id", "external_id", "source_type", "published_at", "content_type",
        "extraction_origin", "canonical_id", "raw_hash",
    ) if key in item}
    record["source_id"] = item["id"]
    if "source_id" in item:
        record["channel_id"] = deepcopy(item["source_id"])
    record["synthetic"] = item.get("extraction_origin") == "synthetic" or item.get("content_type") in ("ocr_mock", "asr_mock")
    if full:
        record["raw_text"] = item["raw_text"]
    return record


def _bounded_output(output):
    """保留完整原文或整项省略；其他过长业务文本标截断，不静默吞内容。"""
    def clip(value, key=""):
        if isinstance(value, str) and key not in ("raw_text", "quote") and len(value) > 2000:
            output["truncated"] = True
            return value[:2000]
        if isinstance(value, dict):return {k: clip(v, k) for k, v in value.items()}
        if isinstance(value, list):return [clip(v, key) for v in value]
        return value
    output["items"] = clip(output["items"])
    # 原文最多4000字符，单条可完整返回；批量超限时可按未返回ID单独读取。
    while len(json.dumps(output, ensure_ascii=False).encode("utf-8")) > 60000 and output["items"]:
        output["items"].pop()
        output["truncated"] = True
    if output["truncated"]:
        output["truncation_note"] = "仅返回部分材料或文本；不得据此声称完整覆盖，可用已知来源ID单独读取或find_evidence分页。"
    return output


def metric_catalog(snapshot):
    """固定字段×快照小时序号；不存在的字段不补值。仅供工具/校验复用。"""
    stats = snapshot["statistics"]
    catalog = {}
    def add(prefix, obj, fields):
        for field in fields:
            if field in obj:
                catalog[f"{prefix}.{field}"] = deepcopy(obj[field])
    add("period", stats.get("period", {}), PERIOD_FIELDS)
    add("risk", stats.get("risk", {}), RISK_FIELDS)
    add("risk.components", stats.get("risk", {}).get("components", {}), COMPONENT_FIELDS)
    for index, hour in enumerate(stats.get("hours", [])):
        add(f"hour.{index}", hour, PERIOD_FIELDS)
        add(f"hour.{index}.risk", hour.get("risk", {}), RISK_FIELDS)
    return catalog


def execute_tool(snapshot, role, name, args):
    """返回独立JSON副本；所有选择只能在该快照内。语法复用B1。"""
    action = AgentDecision.model_validate({"action": "tool", "name": name, "args": args}).root
    if name not in ROLE_TOOLS.get(role, frozenset()):
        raise InvestigationError("FORBIDDEN", "当前Agent无此工具权限")
    args = action.args.model_dump()
    sources = source_map(snapshot)
    stats = snapshot["statistics"]
    output = {"tool": name, "origin": "frozen_snapshot", "items": [], "total": 0, "truncated": False}
    if name == "read_metrics":
        prefix = args["scope"] + "."
        output["items"] = [{"metric_ref": key, "value": value}
                           for key, value in metric_catalog(snapshot).items() if key.startswith(prefix)]
        output["basis"] = {
            "start": snapshot["start"], "end": snapshot["end"],
            "negative_rate_denominator": "known（成功语义判定的独立内容）",
            "coverage_denominator": "unique（独立内容）",
            "scope": "事件成功归属样本；不代表主题全部或全网",
            "topic_period": deepcopy(snapshot.get("topic_period", {})),
            "unassigned_count": len(snapshot.get("unassigned_ids", [])),
            "risk_status": stats.get("risk", {}).get("risk_status"),
            "coverage_note": stats.get("risk", {}).get("coverage_note"),
            "hours": [{"index": i, "hour": h["hour"]} for i, h in enumerate(stats.get("hours", []))],
            "rules": "DEMO_PROPOSAL",
        }
    elif name == "read_sources":
        output["origin"] = "source_statements_not_verified_facts"
        output["items"] = [_source_record(_source(sources, sid), full=True) for sid in dict.fromkeys(args["source_ids"])]
    elif name == "find_evidence":
        opinion_id = args["opinion_id"]
        if opinion_id:
            opinion = next((o for o in stats.get("opinions", []) if o["id"] == opinion_id), None)
            if opinion is None:
                raise InvestigationError("INVALID_REF", "观点不属于本次事件快照")
            members = set(opinion["member_ids"])
            selected = [item for item in sources.values() if item.get("canonical_id", item["id"]) in members]
        else:
            selected = [item for item in sources.values() if any(k in item["raw_text"] for k in args["keywords"])]
        selected.sort(key=lambda item: item["id"])
        start = (args["page"] - 1) * args["page_size"]
        output.update(total=len(selected), page=args["page"], page_size=args["page_size"],
                      truncated=start > 0 or start + args["page_size"] < len(selected))
        for item in selected[start:start + args["page_size"]]:
            item = _source(sources, item["id"])
            positions = [item["raw_text"].find(k) for k in args["keywords"] if k in item["raw_text"]]
            offset = max(min(positions, default=0) - 40, 0)
            quote = item["raw_text"][offset:offset + 300]
            output["items"].append({**_source_record(item), "quote": quote,
                                    "snippet_truncated": len(quote) != len(item["raw_text"])})
        output["origin"] = "source_snippets_not_verified_facts"
        return _bounded_output(output)
    elif name == "read_duplicates":
        item = _source(sources, args["source_id"])
        canonical = item.get("canonical_id", item["id"])
        output["canonical_id"] = canonical
        output["basis"] = "沿用快照去重；同组成员不是多个独立背书，也不认证账号关系"
        members = [row for row in sources.values() if row.get("canonical_id", row["id"]) == canonical]
        output["total"] = len(members)
        output["items"] = [{**_source_record(row), "dedup_basis": {
            key: deepcopy(row[key]) for key in ("duplicate_reason", "dedup_reason", "dedup_distance", "force_unique", "simhash") if key in row
        }} for row in members[:100]]
        output["truncated"] = len(members) > 100
        return _bounded_output(output)
    elif name == "read_analysis":
        kind = args["kind"]
        key = {"explicit_links": "propagation_edges"}.get(kind, kind)
        rows = stats.get(key, [])
        output["origin"] = "derived_candidate_not_original_evidence"
        output["total"] = len(rows)
        for row in rows[:20]:
            if kind == "timeline":
                output["items"].append(_source_record(_source(sources, row["id"])))
            else:
                fields = {"opinions": ("id", "label", "intent", "member_ids", "representative_ids"),
                          "entities": ("id", "name", "type"),
                          "explicit_links": ("source", "target", "type", "evidence_id")}[kind]
                data = {k: deepcopy(row[k]) for k in fields if k in row}
                for field in ("member_ids", "representative_ids"):
                    if len(data.get(field, [])) > 40:
                        data[field] = data[field][:40]
                        output["truncated"] = True
                output["items"].append(data)
        output["truncated"] |= len(rows) > 20
        output["note"] = "先后或共现不证明因果；截断时按已返回ID查原文或用find_evidence分页"
        return _bounded_output(output)
    else:  # read_actions；schema已拒绝其他工具名
        rows = snapshot.get("actions", [])
        output.update(origin="human_records_not_external_facts", total=len(rows),
                      disposition=snapshot.get("event", {}).get("disposition"), truncated=len(rows) > 20)
        output["items"] = [{key: deepcopy(row[key]) for key in (
            "id", "type", "reason", "level", "from_state", "to_state", "actor_id", "created_at", "evidence_ids",
        ) if key in row} for row in rows[:20]]
        return _bounded_output(output)
    output["total"] = len(output["items"])
    return _bounded_output(output)
