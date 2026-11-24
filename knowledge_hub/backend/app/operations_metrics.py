"""基于 PG 问答轮次聚合统计和知识缺口。"""
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta, timezone
import hashlib
from math import ceil, isfinite

from sqlalchemy import func, select

from app.auth import is_system_admin
from app.knowledge import readable
from app.models import AuditEvent, Chunk, Conversation, Department, KnowledgeUnit, QueryTurn, Revision, Task, TurnEvidence, User
from app.operations_faq import normalize_question

SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")


def aware(value):
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def period_dates(period, start, end):
    if start is not None or end is not None:
        return (start, end) if start and end and start <= end else None
    today = datetime.now(SHANGHAI).date()
    return today - timedelta(days=today.weekday()) if period == "week" else today, today


def scoped_turns(user, dates=None, *, user_id=None, department_id=None):
    statement = (select(QueryTurn, User, Department, Task.updated_at)
                 .join(Conversation, Conversation.id == QueryTurn.conversation_id)
                 .join(User, User.id == Conversation.owner_id)
                 .join(Department, Department.id == User.department_id)
                 .join(Task, Task.id == QueryTurn.task_id))
    if not is_system_admin(user):
        statement = statement.where(User.department_id == user.department_id)
    if user_id:
        statement = statement.where(User.id == user_id)
    if department_id:
        statement = statement.where(Department.id == department_id)
    if dates is not None:
        first, last = (datetime.combine(date, time.min, tzinfo=SHANGHAI).astimezone(timezone.utc) for date in dates)
        statement = statement.where(QueryTurn.created_at >= first, QueryTurn.created_at < last + timedelta(days=1))
    return statement


def result_state(turn):
    if turn.status == "failed":
        return "technical_error"
    if turn.status == "completed":
        return turn.retrieval_audit.get("result_state")
    return None


def elapsed(turn, finished_at):
    if turn.status not in {"completed", "failed"} or finished_at is None:
        return None
    return max(0, round((aware(finished_at) - aware(turn.created_at)).total_seconds() * 1000))


def unit_ids(hits):
    return {row["unit_id"] for row in hits if isinstance(row, dict) and isinstance(row.get("unit_id"), str)}


def search_facts(audit):
    yield audit
    for search in audit.get("agent_searches", []):
        if isinstance(search.get("facts"), dict):
            yield search["facts"]


def audit_turn(db, turn, requester, finished_at):
    audit = turn.retrieval_audit
    allowed, blocked, recalled = set(), set(), set()
    for facts in search_facts(audit):
        allowed.update(unit_ids(facts.get("allowed", [])))
        blocked.update(unit_ids(facts.get("blocked", [])))
        blocked.update(unit_ids(facts.get("restricted_probe", {}).get("hits", [])))
        recalled.update(unit_ids(facts.get("direct", facts.get("direct_chunks", []))))
        recalled.update(unit_ids(facts.get("hyde", facts.get("hyde_chunks", []))))
    faq_id = audit.get("faq_id")
    faq_sources = []
    if faq_id:
        evidence = db.scalars(select(TurnEvidence).where(TurnEvidence.turn_id == turn.id,
                                                        TurnEvidence.origin == "retrieval").order_by(TurnEvidence.chunk_id))
        faq_sources = [{field: getattr(item, field) for field in ("unit_id", "revision_id", "chunk_id")} for item in evidence]
    return {"turn_id": turn.id, "conversation_id": turn.conversation_id, "user_id": requester.id,
            "username": requester.username, "created_at": turn.created_at, "question": turn.question,
            "status": turn.status, "result_state": result_state(turn), "recalled_unit_ids": sorted(recalled | allowed | blocked),
            "allowed_unit_ids": sorted(allowed), "blocked_unit_ids": sorted(blocked),
            "faq_id": faq_id, "faq_sources": faq_sources,
            "usage": turn.usage, "duration_ms": elapsed(turn, finished_at)}


def group_gaps(db, user, q="", department_id=None):
    rows = db.execute(scoped_turns(user, department_id=department_id).where(QueryTurn.status == "completed")
                      .order_by(QueryTurn.created_at, QueryTurn.id))
    groups = {}
    term = normalize_question(q)
    for turn, _, department, _ in rows:
        if result_state(turn) != "no_evidence":
            continue
        normalized = normalize_question(turn.question)
        if term and term not in normalized:
            continue
        scope = "system" if is_system_admin(user) else user.department_id
        gap_id = hashlib.sha256(f"{scope}\0{normalized}".encode()).hexdigest()
        scored = []
        for facts in search_facts(turn.retrieval_audit):
            score = facts.get("best_scores", {}).get("authorized_rerank")
            if type(score) in (float, int) and isfinite(score):
                scored.append((score, facts))
        score, best = max(scored, key=lambda entry: entry[0], default=(None, {}))
        if gap_id not in groups:
            groups[gap_id] = {"id": gap_id, "question": turn.question, "frequency": 0, "departments": {},
                              "first_seen_at": turn.created_at, "last_seen_at": turn.created_at,
                              "highest_relevance": None, "type": "no_evidence",
                              "suggested_category_id": None, "source_turn_id": turn.id}
        gap = groups[gap_id]
        gap["frequency"] += 1
        gap["last_seen_at"] = turn.created_at
        counter = gap["departments"].setdefault(department.id, {"id": department.id, "name": department.name, "count": 0})
        counter["count"] += 1
        if score is not None and (gap["highest_relevance"] is None or score > gap["highest_relevance"]):
            gap["highest_relevance"] = score
            gap["type"] = "low_relevance"
            # 首条放行候选只用于类别建议。检查运营员当前读取权限。
            for hit in best.get("allowed", []):
                unit = db.get(KnowledgeUnit, hit["unit_id"])
                if unit and readable(db, user, unit):
                    gap["suggested_category_id"] = unit.category_id
                    break
    for gap in groups.values():
        gap["departments"] = sorted(gap["departments"].values(), key=lambda item: (-item["count"], item["id"]))
    return sorted(groups.values(), key=lambda item: (-item["frequency"], -aware(item["last_seen_at"]).timestamp(), item["id"]))


def _latency_stats(values):
    if not values:
        return {"count": 0, "mean_ms": None, "p95_ms": None}
    ordered = sorted(values)
    return {"count": len(values), "mean_ms": round(sum(values) / len(values), 1),
            "p95_ms": ordered[ceil(len(values) * 0.95) - 1]}


def _latency(days):
    values = [value for row in days.values() for value in row]
    lower = 0
    distribution = []
    for upper in (1000, 3000, 10000, None):
        distribution.append({"min_ms": lower, "max_ms": upper,
                             "count": sum(lower <= value and (upper is None or value < upper) for value in values)})
        lower = upper
    return {**_latency_stats(values), "distribution": distribution,
            "trend": [{"date": day, **_latency_stats(items)} for day, items in sorted(days.items())]}


def _usage_entries(usage):
    source = usage or {}
    calls = source.get("calls")
    return [(call["stage"], call.get("usage")) for call in calls] if calls else list(source.get("stages", {}).items())


def _archived_usage(db, turn_scope):
    rows = db.execute(select(AuditEvent.object_id, AuditEvent.details["attempt_id"].as_string(),
                             AuditEvent.details["usage"]).where(
        AuditEvent.event_type == "query.attempt_archived",
        AuditEvent.object_id.in_(turn_scope.with_only_columns(QueryTurn.id)),
    ).order_by(AuditEvent.created_at, AuditEvent.id))
    archived = defaultdict(dict)
    for turn_id, attempt_id, usage in rows:
        entries = _usage_entries(usage)
        if attempt_id and entries:
            archived[turn_id][attempt_id] = entries
    return archived


def _add_usage(bucket, attempts):
    rerank, stages = [], []
    unknown = False
    for entries in attempts:
        generation = []
        for name, value in entries:
            if name == "rerank":
                rerank.append(value.get("total_tokens") if value else None)
            else:
                generation.append(value)
        stages.extend(generation)
        unknown |= not generation
    measured = [value for value in rerank if type(value) is int and value >= 0]
    if measured:
        bucket["rerank_total_tokens"] = (bucket["rerank_total_tokens"] or 0) + sum(measured)
    bucket["rerank_unknown_turns"] += int(len(measured) < len(rerank))
    for field in ("input_tokens", "output_tokens", "total_tokens"):
        reported = [stage.get(field) if stage else None for stage in stages]
        known = [value for value in reported if type(value) is int and value >= 0]
        if known:
            bucket[field] = (bucket[field] or 0) + sum(known)
        unknown |= len(known) < len(stages)
    bucket["unknown_turns"] += int(unknown)


def dashboard(db, user, dates):
    turn_scope = scoped_turns(user, dates)
    turns = db.execute(turn_scope).all()
    archived = _archived_usage(db, turn_scope)
    pv, failed, faq_hits, covered, uncovered = len(turns), 0, 0, 0, 0
    partial_answers, clarifications = 0, 0
    people, question_labels = set(), {}
    question_counts, citations = Counter(), Counter()
    tokens, durations = {}, {"success": defaultdict(list), "failed": defaultdict(list)}
    for turn, requester, _, end in turns:
        people.add(requester.id)
        normalized = normalize_question(turn.question)
        question_labels.setdefault(normalized, turn.question)
        question_counts[normalized] += 1
        state = result_state(turn)
        faq_hit = turn.status == "completed" and bool(turn.retrieval_audit.get("faq_id"))
        faq_hits += faq_hit
        failed += turn.status == "failed"
        if turn.status == "completed":
            public = turn.retrieval_audit.get("agent_public", {})
            partial_answers += state == "partial_restricted" or public.get("coverage") == "partial"
            clarifications += public.get("response_kind") == "clarification"
        covered += faq_hit or state in {"answered", "partial_restricted"}
        uncovered += not faq_hit and state == "no_evidence"
        day = aware(turn.created_at).astimezone(SHANGHAI).date().isoformat()
        if turn.status in {"completed", "failed"}:
            duration = elapsed(turn, end)
            if duration is not None:
                durations["success" if turn.status == "completed" else "failed"][day].append(duration)
        attempts = archived.get(turn.id, {})
        current = _usage_entries(turn.usage)
        if current:
            attempts[turn.attempt_id] = current
        elif turn.status in {"completed", "failed"} and not faq_hit:
            attempts.setdefault(turn.attempt_id, ())
        if attempts:
            bucket = tokens.setdefault(day, {"date": day, "input_tokens": None, "output_tokens": None,
                                             "total_tokens": None, "unknown_turns": 0,
                                             "rerank_total_tokens": None, "rerank_unknown_turns": 0})
            _add_usage(bucket, attempts.values())
        if turn.status == "completed":
            citations.update({unit_id for unit_id in db.scalars(
                select(Revision.unit_id).join(Chunk, Chunk.revision_id == Revision.id)
                .where(Chunk.id.in_([cite["chunk_id"] for cite in turn.citations]))
            )})
    knowledge = select(func.count()).select_from(KnowledgeUnit).where(KnowledgeUnit.deleted.is_(False))
    effective = (knowledge.join(Revision, Revision.id == KnowledgeUnit.active_revision_id)
                 .where(KnowledgeUnit.enabled.is_(True), Revision.status == "ready"))
    cited_knowledge = []
    for unit_id, count in citations.most_common():
        unit = db.get(KnowledgeUnit, unit_id)
        if unit and (is_system_admin(user) or readable(db, user, unit)):
            cited_knowledge.append({"unit_id": unit_id, "label": unit.title, "count": count})
            if len(cited_knowledge) == 10:
                break
    judged = covered + uncovered
    return {"start": dates[0], "end": dates[1], "pv": pv, "uv": len(people), "failed": failed,
            "partial_answers": partial_answers, "clarifications": clarifications,
            "knowledge_total": db.scalar(knowledge), "knowledge_effective": db.scalar(effective),
            "questions": [{"label": question_labels[key], "count": count} for key, count in question_counts.most_common(10)],
            "cited_knowledge": cited_knowledge, "token_trend": [tokens[day] for day in sorted(tokens)],
            "latency": {key: _latency(days) for key, days in durations.items()},
            "faq_hits": faq_hits, "faq_hit_rate": faq_hits / pv if pv else None,
            "coverage": covered / judged if judged else None, "coverage_excluded": pv - judged}
