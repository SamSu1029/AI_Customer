from typing import TypedDict


class Hit(TypedDict):
    chunk_id: str
    unit_id: str
    revision_id: str
    content_hash: str
    score: float


class Evidence(Hit):
    content: str
    chunk_index: int
    file_title: str
    title_path: list[str]


class QueryState(TypedDict, total=False):
    task_id: str
    attempt_id: str
    original_query: str
    rewritten_query: str
    history: list[dict]
    allowed_revisions: tuple[str, ...]
    denied_revisions: tuple[str, ...]
    direct_chunks: list[Hit]
    hyde_chunks: list[Hit]
    restricted_probe: dict
    retrieved_chunks: list[Hit]
    reranked_chunks: list[Evidence]
    rewrite_usage: dict | None
    hyde_usage: dict | None
    rewrite_attempted: bool
    hyde_attempted: bool
    warnings: list[str]
    hyde_warning: str | None
    retrieval_audit: dict
