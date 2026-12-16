from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.routes.auth import require_edit_permission
from app.db.session import get_db
from app.models import User
from app.schemas import ModelSettingsRead, ModelSettingsTestRequest, ModelSettingsTestResult
from app.schemas import ModelSettingsUpdate
from app.services.image_generation import (
    ImageGenerationError,
    ImageGenerationNotConfiguredError,
    _create_jimeng_image_task,
    is_image_generation_configured,
)
from app.services.llm import LLMNotConfiguredError, LLMResponseError, create_json_chat_completion
from app.services.model_settings import get_runtime_settings, read_model_settings, update_model_settings
from app.services.video_generation import (
    VideoGenerationError,
    VideoGenerationNotConfiguredError,
    create_jimeng_video_task,
    is_video_generation_configured,
)


router = APIRouter(prefix="/model-settings", tags=["model-settings"])
SessionDep = Annotated[Session, Depends(get_db)]


@router.get("", response_model=ModelSettingsRead)
def get_model_settings(
    db: SessionDep,
    _current_user: Annotated[User, Depends(require_edit_permission)],
) -> dict:
    """处理获取模型配置接口；完成身份、Workspace、资源归属和输入校验后返回结构化结果。"""
    return read_model_settings(db)


@router.patch("", response_model=ModelSettingsRead)
def patch_model_settings(
    payload: ModelSettingsUpdate,
    db: SessionDep,
    _current_user: Annotated[User, Depends(require_edit_permission)],
) -> dict:
    """处理patch模型配置接口；完成身份、Workspace、资源归属和输入校验后返回结构化结果。"""
    return update_model_settings(payload.model_dump(exclude_unset=True), db)


@router.post("/test", response_model=ModelSettingsTestResult)
def test_model_settings(
    payload: ModelSettingsTestRequest,
    _current_user: Annotated[User, Depends(require_edit_permission)],
) -> dict:
    # 连通性测试只验证供应商可达，不生成业务素材记录，也不把测试响应写入数据库。
    """验证“模型配置”场景，确保重构后仍满足预期业务与安全边界。"""
    # 先完成认证、Workspace 与资源归属校验，再进入会产生副作用的服务调用。
    if payload.target == "text":
        return _test_text_model()
    if payload.target == "image":
        return _test_image_model()
    return _test_video_model()


def _test_text_model() -> dict:
    """处理test文本模型接口；完成身份、Workspace、资源归属和输入校验后返回结构化结果。"""
    # 先完成认证、Workspace 与资源归属校验，再进入会产生副作用的服务调用。
    settings = get_runtime_settings()
    try:
        response, raw = create_json_chat_completion(
            [
                {
                    "role": "system",
                    "content": "你是一个接口连通性测试助手，只返回 JSON。",
                },
                {
                    "role": "user",
                    "content": '返回 {"ok": true, "message": "ready"}',
                },
            ],
            max_tokens=80,
            temperature=0,
            settings=settings,
        )
    except LLMNotConfiguredError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except LLMResponseError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    if response.get("ok") is not True:
        raise HTTPException(status_code=502, detail="Text model test response must contain ok=true.")
    model = raw.get("model") or settings.llm_model or ""
    return {
        "target": "text",
        "ok": bool(response.get("ok", True)),
        "message": f"Text model is reachable. model={model}",
    }


def _test_image_model() -> dict:
    """处理test图片模型接口；完成身份、Workspace、资源归属和输入校验后返回结构化结果。"""
    # 先完成认证、Workspace 与资源归属校验，再进入会产生副作用的服务调用。
    settings = get_runtime_settings()
    if not is_image_generation_configured(settings):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Image generation provider is not configured.",
        )

    prompt = "电商商品主图连通性测试，白底，商品清晰，专业摄影质感"
    try:
        # 图片测试只创建供应商任务，不下载、不入素材库，避免测试污染运营资产。
        if settings.image_provider == "jimeng":
            task_id = _create_jimeng_image_task(prompt, settings)
        elif settings.image_provider in {"dashscope", "qwen", "aliyun"}:
            from app.services.dashscope_settings import resolve_media_settings
            from app.services.image_generation_qwen import (
                QWEN_SUPPORTED_MODELS,
                _create_qwen_image_task,
                _normalize_qwen_size,
            )

            media_settings = resolve_media_settings(settings, "qwen_image")
            if media_settings.qwen_image_model not in QWEN_SUPPORTED_MODELS:
                raise ImageGenerationNotConfiguredError("Unsupported Qwen image model.")
            task_id = _create_qwen_image_task(
                prompt, _normalize_qwen_size(media_settings.qwen_image_size), media_settings
            )
        else:
            raise ImageGenerationNotConfiguredError("Unsupported image provider.")
    except ImageGenerationNotConfiguredError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ImageGenerationError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    return {
        "target": "image",
        "ok": True,
        "message": f"Image model is reachable. task_id={task_id}",
    }


def _test_video_model() -> dict:
    """处理test视频模型接口；完成身份、Workspace、资源归属和输入校验后返回结构化结果。"""
    # 先完成认证、Workspace 与资源归属校验，再进入会产生副作用的服务调用。
    settings = get_runtime_settings()
    if not is_video_generation_configured(settings):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Video generation provider is not configured.",
        )
    prompt = "电商短视频连通性测试，白底商品展示，专业广告质感，镜头稳定"
    try:
        # 视频测试同样停留在任务创建层，真实素材生成仍必须从创意方案进入任务队列。
        if settings.video_provider == "jimeng":
            task_id = create_jimeng_video_task(prompt, settings)
        elif settings.video_provider in {"dashscope", "qwen", "aliyun"}:
            from app.services.dashscope_settings import resolve_media_settings
            from app.services.video_generation_qwen import (
                WAN_SUPPORTED_MODELS,
                _normalize_wan_duration,
                _normalize_wan_ratio,
                _normalize_wan_resolution,
                create_wan_video_task,
            )

            media_settings = resolve_media_settings(settings, "wan_video")
            if media_settings.wan_video_model not in WAN_SUPPORTED_MODELS:
                raise VideoGenerationNotConfiguredError("Unsupported Wan video model.")
            task_id = create_wan_video_task(
                prompt,
                media_settings,
                resolution=_normalize_wan_resolution(media_settings.wan_video_resolution),
                ratio=_normalize_wan_ratio(media_settings.wan_video_ratio),
                duration=_normalize_wan_duration(media_settings.wan_video_duration),
            )
        else:
            raise VideoGenerationNotConfiguredError("Unsupported video provider.")
    except VideoGenerationNotConfiguredError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except VideoGenerationError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    return {
        "target": "video",
        "ok": True,
        "message": f"Video model is reachable. task_id={task_id}",
    }
