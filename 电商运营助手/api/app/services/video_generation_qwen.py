import time
import uuid
from typing import Any

import httpx
from app.services.dashscope_settings import resolve_media_settings

from app.core.config import API_DIR, Settings, get_settings
from app.models import CreativePlan, CreativePlanType
from app.services.video_generation import (
    VideoGenerationError,
    VideoGenerationNotConfiguredError,
)


GENERATED_VIDEOS_DIR = API_DIR / "uploads" / "generated-videos"

# 万相视频异步接口：先创建任务拿到 task_id，再轮询任务查询接口获取视频。
WAN_TASK_SUBMIT_PATH = "/services/aigc/video-generation/video-synthesis"
WAN_TASK_QUERY_PATH = "/tasks/{task_id}"
WAN_SUPPORTED_MODELS = {"wan3.0-video-prime", "wan3.0-video"}
WAN_FAILED_STATUSES = {"FAILED", "CANCELED", "UNKNOWN"}
WAN_RESOLUTIONS = {"480P", "720P", "1080P"}
WAN_RATIOS = {"adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"}


def is_wan_video_generation_configured(settings: Settings | None = None) -> bool:
    """检查万相视频生成所需配置是否完整。"""
    settings = resolve_media_settings(settings or get_settings(), "wan_video")
    base_url = (settings.wan_video_base_url or "").strip()
    return bool(
        base_url
        and _has_wan_workspace(base_url, settings.wan_video_workspace_id)
        and settings.wan_video_api_key
        and settings.wan_video_model
    )


def generate_video_asset(
    creative_plan: CreativePlan,
    *,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """通过 wan3.0-video-prime 异步接口生成文生视频，并转存到本地。"""
    settings = resolve_media_settings(settings or get_settings(), "wan_video")
    if not is_wan_video_generation_configured(settings):
        raise VideoGenerationNotConfiguredError("Wan video generation provider is not configured.")
    if creative_plan.type != CreativePlanType.VIDEO_SCRIPT:
        raise VideoGenerationError("Only video script plans can generate video assets.")
    if settings.wan_video_model not in WAN_SUPPORTED_MODELS:
        raise VideoGenerationNotConfiguredError(
            "万相视频模型必须为 wan3.0-video-prime 或 wan3.0-video。"
        )

    prompt = _sanitize_video_prompt(_video_prompt(creative_plan))
    workflow = _video_workflow(creative_plan)
    if workflow["reference_images"]:
        raise VideoGenerationError(
            "wan3.0-video-prime 文生视频不接受 reference_images；"
            "图生视频/参考生视频需传入 first_frame、reference_image 等 media 素材。"
        )

    resolution = _normalize_wan_resolution(settings.wan_video_resolution)
    ratio = _normalize_wan_ratio(settings.wan_video_ratio)
    duration = _normalize_wan_duration(settings.wan_video_duration)

    task_id = create_wan_video_task(
        prompt,
        settings,
        resolution=resolution,
        ratio=ratio,
        duration=duration,
    )
    result = poll_wan_video_task(task_id, settings)
    video_url = _extract_wan_video_url(result)
    if not video_url:
        raise VideoGenerationError("Wan video task succeeded but returned no video URL.")
    public_path = _download_generated_video(video_url, creative_plan.id)

    return {
        "provider": "dashscope",
        "model": settings.wan_video_model,
        "size": f"{resolution} {ratio}",
        "resolution": resolution,
        "ratio": ratio,
        "duration": duration,
        "audio": bool(settings.wan_video_audio),
        "prompt": prompt,
        "workflow": workflow,
        "task_id": task_id,
        "source_url": video_url,
        "url": public_path,
        "created_at": int(time.time()),
    }


def create_wan_video_task(
    prompt: str,
    settings: Settings,
    *,
    resolution: str,
    ratio: str,
    duration: int,
) -> str:
    """提交万相文生视频任务，返回 task_id。"""
    payload = {
        "model": settings.wan_video_model,
        "input": {"prompt": prompt},
        "parameters": {
            "resolution": resolution,
            "ratio": ratio,
            "duration": duration,
            "audio": bool(settings.wan_video_audio),
            "prompt_extend": bool(settings.wan_video_prompt_extend),
            "watermark": bool(settings.wan_video_watermark),
            "seed": _normalize_wan_seed(settings.wan_video_seed),
        },
    }
    data = _request_wan_json(
        settings=settings,
        method="POST",
        url=f"{_wan_api_base_url(settings)}{WAN_TASK_SUBMIT_PATH}",
        payload=payload,
        timeout=120,
    )
    task_id = _extract_wan_task_id(data)
    if not task_id:
        raise VideoGenerationError("Wan video response did not contain task_id.")
    return task_id


def poll_wan_video_task(task_id: str, settings: Settings) -> dict[str, Any]:
    """轮询万相视频任务，直到成功、失败或超时。"""
    max_attempts = max(settings.wan_video_poll_max_attempts, 1)
    interval = max(settings.wan_video_poll_interval_seconds, 1)
    url = f"{_wan_api_base_url(settings)}{WAN_TASK_QUERY_PATH.format(task_id=task_id)}"

    for _attempt in range(max_attempts):
        data = _request_wan_json(
            settings=settings,
            method="GET",
            url=url,
            timeout=30,
        )
        status_value = _wan_task_status(data)
        if status_value == "SUCCEEDED":
            if _extract_wan_video_url(data):
                return data
            raise VideoGenerationError("Wan video task succeeded but returned no video URL.")
        if status_value in WAN_FAILED_STATUSES:
            raise VideoGenerationError(_wan_task_error(data, status_value))
        time.sleep(interval)

    raise VideoGenerationError("Wan video task timed out.")


def _request_wan_json(
    *,
    settings: Settings,
    method: str,
    url: str,
    timeout: int,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """发送 DashScope 请求，并统一处理 HTTP 与业务错误。"""
    api_key = (settings.wan_video_api_key or "").strip()
    if not api_key:
        raise VideoGenerationNotConfiguredError("WAN_VIDEO_API_KEY is not configured.")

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
        raise VideoGenerationError(_provider_error_detail(exc.response)) from exc
    except httpx.HTTPError as exc:
        raise VideoGenerationError(_http_error_detail("Wan video request failed", exc)) from exc
    except ValueError as exc:
        raise VideoGenerationError(f"Wan video response is not valid JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise VideoGenerationError(f"Unexpected Wan video response: {str(data)[:500]}")
    code = data.get("code")
    if code:
        raise VideoGenerationError(f"{code}: {data.get('message') or str(data)[:500]}")
    return data


def _wan_api_base_url(settings: Settings) -> str:
    """解析接口基础地址，并替换业务空间占位符。"""
    base_url = (settings.wan_video_base_url or "").strip().rstrip("/")
    if not base_url:
        raise VideoGenerationNotConfiguredError("WAN_VIDEO_BASE_URL is not configured.")
    if "{workspace_id}" in base_url or "{WorkspaceId}" in base_url:
        workspace_id = (settings.wan_video_workspace_id or "").strip()
        if not workspace_id:
            raise VideoGenerationNotConfiguredError(
                "WAN_VIDEO_WORKSPACE_ID is required when WAN_VIDEO_BASE_URL contains {workspace_id}."
            )
        base_url = base_url.replace("{workspace_id}", workspace_id).replace(
            "{WorkspaceId}", workspace_id
        )
    return base_url


def _has_wan_workspace(base_url: str, workspace_id: str | None) -> bool:
    """检查业务空间占位符是否已配置，避免调用时才报错。"""
    if "{workspace_id}" not in base_url and "{WorkspaceId}" not in base_url:
        return True
    return bool((workspace_id or "").strip())


def _extract_wan_task_id(data: dict[str, Any]) -> str:
    """从提交响应中提取 task_id。"""
    for container in (data.get("output"), data):
        if isinstance(container, dict) and isinstance(container.get("task_id"), str):
            return container["task_id"]
    return ""


def _wan_task_status(data: dict[str, Any]) -> str:
    """读取并标准化任务状态。"""
    output = data.get("output")
    if isinstance(output, dict) and isinstance(output.get("task_status"), str):
        return output["task_status"].upper()
    if isinstance(data.get("task_status"), str):
        return data["task_status"].upper()
    return ""


def _wan_task_error(data: dict[str, Any], status_value: str) -> str:
    """拼接任务失败时的错误码与信息。"""
    output = data.get("output") if isinstance(data.get("output"), dict) else {}
    code = output.get("code") or data.get("code") or status_value
    message = output.get("message") or data.get("message") or "Wan video task failed."
    return f"Wan video task {status_value}: {code}: {message}"


def _extract_wan_video_url(data: dict[str, Any]) -> str:
    """从任务结果中提取视频 URL。"""
    for container in (data.get("output"), data):
        if not isinstance(container, dict):
            continue
        for key in ("video_url", "url"):
            value = container.get(key)
            if isinstance(value, str) and value:
                return value
        for key in ("video_urls", "urls", "result_urls"):
            value = container.get(key)
            if isinstance(value, list) and value and isinstance(value[0], str):
                return value[0]
    return ""


def _normalize_wan_resolution(resolution: str) -> str:
    """校验并标准化分辨率档位。"""
    value = (resolution or "1080P").strip().upper()
    if value not in WAN_RESOLUTIONS:
        raise VideoGenerationError("万相视频分辨率仅支持 480P、720P、1080P。")
    return value


def _normalize_wan_ratio(ratio: str) -> str:
    """校验并标准化画幅比例。"""
    value = (ratio or "adaptive").strip().lower()
    if value not in WAN_RATIOS:
        raise VideoGenerationError(
            "万相视频画幅比例仅支持 adaptive、21:9、16:9、4:3、1:1、3:4、9:16。"
        )
    return value


def _normalize_wan_duration(duration: int) -> int:
    """校验文生视频时长，-1 表示由模型智能推荐。"""
    if duration == -1:
        return duration
    if 2 <= duration <= 30:
        return duration
    raise VideoGenerationError("wan3.0 文生视频时长仅支持 2-30 秒，或 -1 表示智能时长。")


def _normalize_wan_seed(seed: int) -> int:
    """校验随机种子，-1 表示由系统随机生成。"""
    if seed == -1:
        return seed
    if 0 <= seed <= 2147483647:
        return seed
    raise VideoGenerationError("WAN_VIDEO_SEED 仅支持 -1 或 0-2147483647。")


def _video_prompt(creative_plan: CreativePlan) -> str:
    """优先使用方案中的 video_prompt，否则按脚本字段拼装提示词。"""
    content = creative_plan.content or {}
    prompt = content.get("video_prompt")
    if isinstance(prompt, str) and prompt.strip():
        return prompt.strip()

    scene_lines: list[str] = []
    scenes = content.get("scenes", [])
    if isinstance(scenes, list):
        for scene in scenes:
            if not isinstance(scene, dict):
                continue
            visual = scene.get("visual", "")
            if isinstance(visual, str) and visual.strip():
                scene_lines.append(visual.strip())

    parts = [
        f"电商短视频，脚本标题：{creative_plan.title}",
        f"核心角度：{content.get('angle', '')}",
        f"开头钩子：{content.get('hook', '')}",
        "镜头画面：" + "；".join(scene_lines),
        f"转化引导：{content.get('cta', '')}",
        "商业广告质感，画面干净，产品主体清晰，适合电商信息流投放。",
    ]
    workflow_lines = _workflow_prompt_lines(content)
    if workflow_lines:
        parts.insert(-1, workflow_lines)
    return "\n".join(part for part in parts if part.strip())


def _video_workflow(creative_plan: CreativePlan) -> dict[str, Any]:
    """整理参考图、字幕、配音等 workflow 元数据，便于素材审核。"""
    content = creative_plan.content or {}
    reference_images = _string_list(content.get("reference_images"))
    return {
        "mode": "image_to_video" if reference_images else "text_to_video",
        "reference_images": reference_images,
        "subtitle_lines": _string_list(content.get("subtitle_lines")),
        "voiceover_text": _string_value(content.get("voiceover_text")),
        "edit_notes": _string_value(content.get("edit_notes")),
    }


def _workflow_prompt_lines(content: dict) -> str:
    """把 workflow 元数据转成提示词补充行。"""
    lines: list[str] = []
    if _string_list(content.get("reference_images")):
        lines.append("Reference image: keep the product shape, package texture, and hero color consistent.")
    subtitle_lines = _string_list(content.get("subtitle_lines"))
    if subtitle_lines:
        lines.append("Subtitle beats: " + " / ".join(subtitle_lines[:6]))
    voiceover_text = _string_value(content.get("voiceover_text"))
    if voiceover_text:
        lines.append("Voiceover: " + voiceover_text)
    edit_notes = _string_value(content.get("edit_notes"))
    if edit_notes:
        lines.append("Editing notes: " + edit_notes)
    return "\n".join(lines)


def _string_list(value: object) -> list[str]:
    """把字符串或字符串数组规范成非空列表。"""
    if isinstance(value, list):
        return [item.strip() for item in value if isinstance(item, str) and item.strip()]
    if isinstance(value, str):
        return [item.strip() for item in value.splitlines() if item.strip()]
    return []


def _string_value(value: object) -> str:
    """读取非空字符串。"""
    return value.strip() if isinstance(value, str) else ""


def _sanitize_video_prompt(prompt: str) -> str:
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


def _download_generated_video(video_url: str, creative_plan_id: int) -> str:
    """下载生成视频并返回本地可访问路径。"""
    GENERATED_VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"video-plan-{creative_plan_id}-{uuid.uuid4().hex}.mp4"
    output_path = GENERATED_VIDEOS_DIR / filename

    # 万相返回的视频 URL 有效期约 24 小时，必须及时转存到本地 uploads。
    try:
        with httpx.Client(timeout=180, follow_redirects=True) as client:
            response = client.get(video_url)
            response.raise_for_status()
    except httpx.HTTPError as exc:
        raise VideoGenerationError(
            _http_error_detail("Generated video download failed", exc)
        ) from exc

    output_path.write_bytes(response.content)
    return f"/uploads/generated-videos/{filename}"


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
