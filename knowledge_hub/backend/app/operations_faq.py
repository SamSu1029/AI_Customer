"""FAQ 热缓存和来源复核。所有命中按读者当前权限验证。"""
from dataclasses import dataclass
import math
from threading import Lock
import unicodedata
from weakref import WeakKeyDictionary

from sqlalchemy import select

from app.models import FaqEntry, PlatformState
from app.query_access import valid_evidence


@dataclass(frozen=True)
class FaqSource:
    unit_id: str
    revision_id: str
    chunk_id: str
    content_hash: str


def normalize_question(question):
    text = unicodedata.normalize("NFKC", question).casefold()
    return " ".join(text.split()).strip("?!。 ")


def sources_readable(db, user, sources):
    return bool(sources) and all(valid_evidence(db, user, FaqSource(
        source["unit_id"], source["revision_id"], source["chunk_id"], source["content_hash"],
    )) for source in sources)


def faq_data(db, user, faq, *, source_access=None):
    if source_access is None:
        source_access = sources_readable(db, user, faq.sources)
    return {"id": faq.id, "status": faq.status, "enabled": faq.enabled and source_access, "question": faq.question,
            "aliases": faq.aliases, "answer": faq.answer if source_access else None,
            "frequency": faq.frequency, "confidence": faq.confidence, "confidence_basis": faq.confidence_basis,
            "sources": [{field: source[field] for field in ("unit_id", "revision_id", "chunk_id")}
                        for source in faq.sources] if source_access else [],
            "created_at": faq.created_at, "updated_at": faq.updated_at}


@dataclass(frozen=True)
class CachedFaq:
    id: str
    question: str
    aliases: tuple[str, ...]
    answer: str
    sources: tuple[dict, ...]
    vector: tuple[float, ...]


_cache = WeakKeyDictionary()
_cache_lock = Lock()


def _cached_faqs(db):
    # 对外部事务/连接过的测试 Session 不使用进程共享缓存。
    bind = db.get_bind()
    with _cache_lock:
        epoch = db.scalar(select(PlatformState.faq_epoch).where(PlatformState.id == 1))
        cached = _cache.get(bind)
        if cached and cached[0] == epoch:
            return cached[1]
        rows = db.scalars(select(FaqEntry).where(FaqEntry.status == "published", FaqEntry.enabled.is_(True))
                          .order_by(FaqEntry.frequency.desc(), FaqEntry.id))
        entries = tuple(CachedFaq(row.id, row.question,
                                  tuple(normalize_question(text) for text in [row.question, *row.aliases]),
                                  row.answer, tuple(row.sources), tuple(row.vector or ())) for row in rows)
        _cache[bind] = epoch, entries
        return entries


def _hit(entry):
    return {"id": entry.id, "question": entry.question, "answer": entry.answer,
            "sources": [dict(source) for source in entry.sources]}


def _exact_entries(entries, question):
    normalized = normalize_question(question)
    return (entry for entry in entries if normalized in entry.aliases)


def _consistent_hit(db, user, candidates):
    first, answer = None, None
    for entry in candidates:
        if not sources_readable(db, user, entry.sources):
            continue
        normalized = " ".join(entry.answer.split())
        if first is None:
            first, answer = entry, normalized
        elif normalized != answer:
            return None, True
    return (_hit(first) if first else None), False


def match_exact(db, user, question):
    result, _ = _consistent_hit(db, user, _exact_entries(_cached_faqs(db), question))
    return result


def cosine(left, right):
    if not left or len(left) != len(right):
        return -1.0
    denominator = math.sqrt(sum(value * value for value in left) * sum(value * value for value in right))
    return sum(a * b for a, b in zip(left, right, strict=True)) / denominator if denominator else -1.0


def match_semantic(db, user, vector, *, question=None):
    entries = _cached_faqs(db)
    if question is not None:
        exact, conflict = _consistent_hit(db, user, _exact_entries(entries, question))
        if exact is not None or conflict:
            return exact
    ranked = sorted(((cosine(vector, entry.vector), entry) for entry in entries),
                    key=lambda pair: pair[0], reverse=True)
    result, _ = _consistent_hit(db, user, (entry for score, entry in ranked if score >= 0.92))
    return result


def suggestions(db, user, question):
    normalized = normalize_question(question)
    if not normalized:
        return []
    matches = []
    for entry in _cached_faqs(db):
        if any(normalized in text for text in entry.aliases) and sources_readable(db, user, entry.sources):
            matches.append({"id": entry.id, "question": entry.question})
            if len(matches) == 8:
                break
    return matches
