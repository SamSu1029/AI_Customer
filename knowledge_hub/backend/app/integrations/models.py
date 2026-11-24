"""本项目的 LangChain 模型工厂及非流式调用。"""
from app.errors import ExternalServiceError


def create_chat_model(settings):
    if not (settings.chat_model and settings.model_base_url and settings.model_api_key.get_secret_value()):
        raise ExternalServiceError("问答模型尚未配置", code="QUERY_MODEL_CONFIG")
    return _create_model(settings, settings.chat_model, temperature=0)


def create_vision_model(settings):
    if not (settings.vision_model and settings.model_base_url and settings.model_api_key.get_secret_value()):
        raise ExternalServiceError("视觉模型尚未配置", code="VISION_MODEL_CONFIG")
    return _create_model(settings, settings.vision_model, temperature=0.1)


def _create_model(settings, model, *, temperature):
    from langchain.chat_models import init_chat_model

    return init_chat_model(model=model, model_provider="openai",
                           api_key=settings.model_api_key.get_secret_value(), base_url=settings.model_base_url,
                           temperature=temperature, timeout=60, max_retries=0)


def hyde_request_options(settings):
    """已验证支持切换思考模式的 Qwen3.8 Flash，短检索文本直接生成。"""
    model = settings.chat_model
    if model == "qwen3.8-flash" or model.startswith("qwen3.8-flash-"):
        return {"extra_body": {"enable_thinking": False}}
    return {}


def invoke_chat(settings, messages, *, max_tokens, extra_body=None):
    from openai import APIError

    try:
        options = {"extra_body": extra_body} if extra_body is not None else {}
        result = create_chat_model(settings).invoke(messages, max_tokens=max_tokens, **options)
    except APIError:
        raise ExternalServiceError("问答模型调用失败", code="QUERY_MODEL_REQUEST") from None
    usage = getattr(result, "usage_metadata", None)
    return result.content, usage
