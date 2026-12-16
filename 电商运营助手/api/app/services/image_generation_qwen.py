import time
import uuid
from typing import Any

import httpx
from app.services.dashscope_settings import resolve_media_settings

from app.core.config import API_DIR, Settings, get_settings
from app.models import CreativePlan, CreativePlanType
from app.services.image_generation import (
    ImageGenerationError,
    ImageGenerationNotConfiguredError,
)


UPLOADS_DIR = API_DIR / "uploads"
GENERATED_IMAGES_DIR = UPLOADS_DIR / "generated"

# 千问图像异步接口与同步接口地址不同，提交请求时必须携带 X-DashScope-Async: enable。
QWEN_TASK_SUBMIT_PATH = "/services/aigc/image-generation/generation"
QWEN_TASK_QUERY_PATH = "/tasks/{task_id}"
QWEN_SUPPORTED_MODELS = {"qwen-image-3.0", "qwen-image-3.0-pro"}
QWEN_FAILED_STATUSES = {"FAILED", "CANCELED", "UNKNOWN"}


def is_qwen_image_generation_configured(settings: Settings | None = None) -> bool:
    """检查千问图片生成所需配置是否完整。"""
    settings = resolve_media_settings(settings or get_settings(), "qwen_image")
    base_url = (settings.qwen_image_base_url or "").strip()
    return bool(
        base_url
        and _has_qwen_workspace(base_url, settings.qwen_image_workspace_id)
        and settings.qwen_image_api_key
        and settings.qwen_image_model
    )


def generate_main_image_asset_by_qwen(
    creative_plan: CreativePlan,
    *,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """通过 qwen-image-3.0 异步接口生成主图，并转存到本地。"""
    settings = resolve_media_settings(settings or get_settings(), "qwen_image")
    if not is_qwen_image_generation_configured(settings):
        raise ImageGenerationNotConfiguredError("Qwen image generation provider is not configured.")
    if creative_plan.type != CreativePlanType.MAIN_IMAGE:
        raise ImageGenerationError("Only main image plans can generate image assets.")
    if settings.qwen_image_model not in QWEN_SUPPORTED_MODELS:
        raise ImageGenerationNotConfiguredError(
            "千问图片模型必须为 qwen-image-3.0 或 qwen-image-3.0-pro。"
        )

    # 生成前清洗 prompt，减少不可见字符和特殊货币符号导致供应商接口解析失败的概率。
    prompt = _sanitize_image_prompt(_main_image_prompt(creative_plan))
    size = _normalize_qwen_size(settings.qwen_image_size)
    task_id = _create_qwen_image_task(prompt, size, settings)
    result = _poll_qwen_image_task(task_id, settings)
    image_url = _extract_qwen_image_url(result)
    if not image_url:
        raise ImageGenerationError("Qwen image task succeeded but returned no image URL.")
    public_path = _download_generated_image(image_url, creative_plan.id)
    return {
        "provider": "dashscope",
        "model": settings.qwen_image_model,
        "size": size,
        "prompt": prompt,
        "task_id": task_id,
        "source_url": image_url,
        "url": public_path,
        "created_at": int(time.time()),
    }


def _create_qwen_image_task(prompt: str, size: str, settings: Settings) -> str:
    """提交异步文生图任务，返回 task_id。"""
    # 千问文生图使用单轮 messages 结构，content 中有且只有一个 text 对象。
    payload: dict[str, Any] = {
        "model": settings.qwen_image_model,
        "input": {
            "messages": [
                {
                    "role": "user",
                    "content": [{"text": prompt}],
                }
            ]
        },
        "parameters": _qwen_parameters(settings, size),
    }
    data = _request_qwen_json(
        settings=settings,
        method="POST",
        url=f"{_qwen_api_base_url(settings)}{QWEN_TASK_SUBMIT_PATH}",
        payload=payload,
        timeout=120,
    )
    task_id = _extract_qwen_task_id(data)
    if not task_id:
        raise ImageGenerationError("Qwen image response did not contain task_id.")
    return task_id


def _qwen_parameters(settings: Settings, size: str) -> dict[str, Any]:
    """组装 qwen-image-3.0 支持的生成参数。"""
    parameters: dict[str, Any] = {
        "prompt_extend": bool(settings.qwen_image_prompt_extend),
        "n": max(1, min(int(settings.qwen_image_n or 1), 6)),
        "size": size,
        "watermark": bool(settings.qwen_image_watermark),
    }
    # negative_prompt 仅 qwen-image-3.0 系列支持，最多 500 字符。
    negative_prompt = (settings.qwen_image_negative_prompt or "").strip()
    if negative_prompt:
        parameters["negative_prompt"] = negative_prompt[:500]
    return parameters


def _poll_qwen_image_task(task_id: str, settings: Settings) -> dict[str, Any]:
    """轮询任务状态，直到成功、失败或超时。"""
    max_attempts = max(settings.qwen_image_poll_max_attempts, 1)
    interval = max(settings.qwen_image_poll_interval_seconds, 1)
    url = f"{_qwen_api_base_url(settings)}{QWEN_TASK_QUERY_PATH.format(task_id=task_id)}"

    for _attempt in range(max_attempts):
        data = _request_qwen_json(
            settings=settings,
            method="GET",
            url=url,
            timeout=30,
        )
        status_value = _qwen_task_status(data)
        if status_value == "SUCCEEDED":
            if _extract_qwen_image_url(data):
                return data
            raise ImageGenerationError("Qwen image task succeeded but returned no image URL.")
        if status_value in QWEN_FAILED_STATUSES:
            raise ImageGenerationError(_qwen_task_error(data, status_value))
        time.sleep(interval)

    raise ImageGenerationError("Qwen image task timed out.")


def _request_qwen_json(
    *,
    settings: Settings,
    method: str,
    url: str,
    timeout: int,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """发送 DashScope 请求，并统一处理 HTTP 与业务错误。"""
    api_key = (settings.qwen_image_api_key or "").strip()
    if not api_key:
        raise ImageGenerationNotConfiguredError("QWEN_IMAGE_API_KEY is not configured.")

    headers = {"Authorization": f"Bearer {api_key}"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
        headers["X-DashScope-Async"] = "enable"

    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request(method, url, json=payload, headers=headers)
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPStatusError as exc:
        raise ImageGenerationError(_provider_error_detail(exc.response)) from exc
    except httpx.HTTPError as exc:
        raise ImageGenerationError(_http_error_detail("Qwen image request failed", exc)) from exc
    except ValueError as exc:
        raise ImageGenerationError(f"Qwen image response is not valid JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise ImageGenerationError(f"Unexpected Qwen image response: {str(data)[:500]}")
    code = data.get("code")
    if code:
        raise ImageGenerationError(f"{code}: {data.get('message') or str(data)[:500]}")
    return data


def _qwen_api_base_url(settings: Settings) -> str:
    """解析接口基础地址，并替换业务空间占位符。"""
    base_url = (settings.qwen_image_base_url or "").strip().rstrip("/")
    if not base_url:
        raise ImageGenerationNotConfiguredError("QWEN_IMAGE_BASE_URL is not configured.")
    if "{workspace_id}" in base_url or "{WorkspaceId}" in base_url:
        workspace_id = (settings.qwen_image_workspace_id or "").strip()
        if not workspace_id:
            raise ImageGenerationNotConfiguredError(
                "QWEN_IMAGE_WORKSPACE_ID is required when QWEN_IMAGE_BASE_URL contains {workspace_id}."
            )
        base_url = base_url.replace("{workspace_id}", workspace_id).replace(
            "{WorkspaceId}", workspace_id
        )
    return base_url


def _has_qwen_workspace(base_url: str, workspace_id: str | None) -> bool:
    """检查业务空间占位符是否已配置，避免调用时才报错。"""
    if "{workspace_id}" not in base_url and "{WorkspaceId}" not in base_url:
        return True
    return bool((workspace_id or "").strip())


def _extract_qwen_task_id(data: dict[str, Any]) -> str:
    """从提交响应中提取 task_id。"""
    for container in (data.get("output"), data):
        if isinstance(container, dict) and isinstance(container.get("task_id"), str):
            return container["task_id"]
    return ""


def _qwen_task_status(data: dict[str, Any]) -> str:
    """读取并标准化任务状态。"""
    output = data.get("output")
    if isinstance(output, dict) and isinstance(output.get("task_status"), str):
        return output["task_status"].upper()
    if isinstance(data.get("task_status"), str):
        return data["task_status"].upper()
    return ""


def _qwen_task_error(data: dict[str, Any], status_value: str) -> str:
    """拼接任务失败时的错误码与信息。"""
    output = data.get("output") if isinstance(data.get("output"), dict) else {}
    code = output.get("code") or data.get("code") or status_value
    message = output.get("message") or data.get("message") or "Qwen image task failed."
    return f"Qwen image task {status_value}: {code}: {message}"


def _extract_qwen_image_url(data: dict[str, Any]) -> str:
    """从任务结果中提取图片 URL。"""
    # qwen-image-3.0 的结果位于 output.choices[].message.content[].image；
    # 同时兼容旧版 results[].url，便于后续切换同系列模型。
    for container in (data.get("output"), data):
        if not isinstance(container, dict):
            continue

        choices = container.get("choices")
        if isinstance(choices, list):
            for choice in choices:
                if not isinstance(choice, dict):
                    continue
                message = choice.get("message")
                if not isinstance(message, dict):
                    continue
                content = message.get("content")
                if not isinstance(content, list):
                    continue
                for item in content:
                    if not isinstance(item, dict):
                        continue
                    image_url = item.get("image")
                    if isinstance(image_url, str) and image_url:
                        return image_url

        results = container.get("results")
        if isinstance(results, list):
            for result in results:
                if not isinstance(result, dict):
                    continue
                for key in ("url", "image_url", "image"):
                    value = result.get(key)
                    if isinstance(value, str) and value:
                        return value
    return ""


def _normalize_qwen_size(size: str) -> str:
    """将尺寸规范为 qwen 要求的“宽*高”格式。"""
    # 单边限制 512-2048 像素；非法值回退到 1024*1024。
    normalized = (size or "").strip().replace("x", "*").replace("X", "*").replace("×", "*")
    parts = normalized.split("*", 1)
    if len(parts) != 2:
        return "1024*1024"
    try:
        width = int(parts[0])
        height = int(parts[1])
    except ValueError:
        return "1024*1024"
    width = min(max(width, 512), 2048)
    height = min(max(height, 512), 2048)
    return f"{width}*{height}"


def _main_image_prompt(creative_plan: CreativePlan) -> str:
    """优先使用方案中的 image_prompt，否则按方案字段拼装提示词。"""
    content = creative_plan.content or {}
    image_prompt = content.get("image_prompt")
    if isinstance(image_prompt, str) and image_prompt.strip():
        return image_prompt.strip()

    prompt_parts = [
        f"电商商品主图，方案标题：{creative_plan.title}",
        f"主文案：{content.get('headline', '')}",
        f"副文案：{content.get('sub_headline', '')}",
        f"画面布局：{content.get('layout', '')}",
        f"视觉重点：{content.get('visual_focus', '')}",
        "干净背景，商品主体清晰，商业摄影质感，适合电商首图。",
    ]
    return "\n".join(part for part in prompt_parts if part.strip())


def _sanitize_image_prompt(prompt: str) -> str:
    """替换易导致接口解析失败的特殊字符，并移除控制字符。"""
    replacements = {
        "\u00a5": "yuan",
        "\uffe5": "yuan",
        "\u201c": "\"",
        "\u201d": "\"",
        "\u2018": "'",
        "\u2019": "'",
        "\u2028": "\n",
        "\u2029": "\n",
    }
    for old, new in replacements.items():
        prompt = prompt.replace(old, new)

    return "".join(
        char for char in prompt if char in {"\n", "\t"} or ord(char) >= 32
    ).strip()


def _download_generated_image(image_url: str, creative_plan_id: int) -> str:
    """下载生成图片并返回本地可访问路径。"""
    GENERATED_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"main-image-plan-{creative_plan_id}-{uuid.uuid4().hex}.png"
    output_path = GENERATED_IMAGES_DIR / filename

    # 千问返回的图片 URL 有效期约 24 小时，必须及时转存到本地 uploads。
    try:
        with httpx.Client(timeout=120, follow_redirects=True) as client:
            response = client.get(image_url)
            response.raise_for_status()
    except httpx.HTTPError as exc:
        raise ImageGenerationError(_http_error_detail("Generated image download failed", exc)) from exc

    output_path.write_bytes(response.content)
    return f"/uploads/generated/{filename}"


def _provider_error_detail(response: httpx.Response) -> str:
    """提取供应商 HTTP 错误响应内容。"""
    try:
        data = response.json()
    except ValueError:
        return response.text[:500]
    return str(data)[:500]


def _http_error_detail(message: str, exc: httpx.HTTPError) -> str:
    """格式化 httpx 异常信息。"""
    return f"{message}: {type(exc).__name__}: {exc}"
