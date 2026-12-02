"""对外纯检索 HTTP 契约；正文始终来自权限复核后的数据库切片。"""
from time import monotonic
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import Field, StringConstraints, model_validator
from sqlalchemy.exc import SQLAlchemyError

from app.errors import AppError
from app.main import DB, Identity
from app.schemas import Input
from app.retrieval_service import authorize_scope, failure, resolve_hits
from app.retrieval_transport import exchange

router = APIRouter(prefix="/api/v1/retrieval", tags=["retrieval"])


class ScopeItem(Input):
    unit_id: UUID
    revision_id: UUID


class RetrievalInput(Input):
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    top_k: int = Field(default=5, ge=1, le=5, strict=True)
    scope: list[ScopeItem] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def distinct_units(self):
        if len({item.unit_id for item in self.scope}) != len(self.scope):
            raise ValueError("每个资料只能指定一个修订")
        return self


@router.post("/search")
def search(body: RetrievalInput, request: Request, user: Identity, db: DB):
    request_id, start = str(uuid4()), monotonic()
    scope = [item.model_dump(mode="json") for item in body.scope]
    payload = {"request_id": request_id, "user_id": user.id, "token_version": user.token_version,
               "query": body.query, "top_k": body.top_k, "scope": scope}
    try:
        authorize_scope(db, user.id, user.token_version, scope)
        # 等待模型时释放请求数据库事务，出口使用新 Session 复核最新权限。
        db.rollback()
        result = exchange(request.app.state.settings, payload)
        if "error" in result:
            error = result["error"]
            raise failure(error["code"], error["http_status"], error["message"])
        with request.app.state.sessions() as fresh:
            units = authorize_scope(fresh, payload["user_id"], payload["token_version"], scope)
            hits = resolve_hits(fresh, units, result["hits"])
        return {"status": "OK" if hits else "EMPTY", "request_id": request_id,
                "duration_ms": round((monotonic() - start) * 1000), "hits": hits}
    except SQLAlchemyError:
        error = failure("DEPENDENCY_UNAVAILABLE", 503, "数据服务暂时不可用")
    except AppError as exc:
        error = exc
    return JSONResponse({"status": "ERROR", "code": error.code, "message": error.message,
                         "request_id": request_id, "duration_ms": round((monotonic() - start) * 1000)},
                        status_code=error.http_status)
