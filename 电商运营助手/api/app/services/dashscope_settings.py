"""百炼媒体默认复用环境中的 LLM 凭证，仅转换接口路径。"""
from types import SimpleNamespace
from urllib.parse import urlsplit, urlunsplit


def resolve_media_settings(settings, prefix: str):
    values = settings.model_dump() if hasattr(settings, "model_dump") else vars(settings).copy()
    key = f"{prefix}_api_key"
    base = f"{prefix}_base_url"
    values[key] = values.get(key) or values.get("llm_api_key")
    if not values.get(base):
        url = values.get("llm_base_url") or ""
        parts = urlsplit(url.strip().rstrip("/"))
        path = parts.path
        for suffix in ("/compatible-mode/v1/chat/completions", "/compatible-mode/v1"):
            if path.endswith(suffix):
                path = path[:-len(suffix)] + "/api/v1"
                break
        if not path:
            path = "/api/v1"
        values[base] = urlunsplit((parts.scheme, parts.netloc, path, "", "")) if url else ""
    return SimpleNamespace(**values)
