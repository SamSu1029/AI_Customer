"""复用 DashScope 重排协议，返回输入位置及相关性分数。"""
from collections.abc import Mapping
from http import HTTPStatus
from math import isfinite

from app.errors import ExternalServiceError


def _reported_usage(response):
    usage = getattr(response, "usage", None)
    tokens = {}
    for field in ("input_tokens", "output_tokens", "total_tokens"):
        value = usage.get(field) if isinstance(usage, Mapping) else getattr(usage, field, None)
        if type(value) is int and value >= 0:
            tokens[field] = value
    return tokens or None


def rerank_texts(query, texts, settings, *, record_usage=None, before_request=None):
    if not texts:
        return []
    if not (settings.rerank_model and settings.rerank_base_url and settings.rerank_api_key.get_secret_value()):
        raise ExternalServiceError("重排模型尚未配置", code="QUERY_RERANK_CONFIG")
    import dashscope
    from dashscope.common.error import DashScopeException
    from requests.exceptions import RequestException

    # 到达SDK请求边界才登记已发起。超时或未回用量保持未知。
    timeout = before_request() if before_request is not None else 60
    if record_usage is not None:
        record_usage(None)
    try:
        response = dashscope.TextReRank.call(
            model=settings.rerank_model, query=query, documents=texts, top_n=len(texts), return_documents=False,
            api_key=settings.rerank_api_key.get_secret_value(), base_address=settings.rerank_base_url.rstrip("/"),
            request_timeout=timeout,
        )
    except (RequestException, DashScopeException):
        raise ExternalServiceError("重排服务请求失败", code="QUERY_RERANK_REQUEST") from None
    if record_usage is not None:
        measured = _reported_usage(response)
        if measured is not None:
            record_usage(measured)
    if response.status_code != HTTPStatus.OK:
        raise ExternalServiceError("重排服务返回失败状态", code="QUERY_RERANK_REQUEST")

    try:
        scores = {}
        for item in response.output.results:
            index = item["index"]
            score = float(item["relevance_score"])
            if type(index) is not int or not 0 <= index < len(texts) or index in scores or not isfinite(score):
                raise ValueError("invalid rerank row")
            scores[index] = score
        if len(scores) != len(texts):
            raise ValueError("incomplete rerank response")
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        raise ExternalServiceError("重排服务返回格式异常", code="QUERY_RERANK_RESPONSE") from None
    return list(scores.items())
