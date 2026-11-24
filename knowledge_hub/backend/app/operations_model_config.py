"""管理模型覆盖配置，并为模型调用读取任务内配置快照。"""
import base64
from datetime import datetime, timezone
import hmac
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, SecretStr, StringConstraints, field_validator
from sqlalchemy import select

from app.auth import is_system_admin
from app.errors import ExternalServiceError
from app.main import DB, Identity
from app.models import AuditEvent, ModelConfig, PlatformState
from app.schemas import Input

ModelUsage = Literal["chat", "vision", "rerank"]
MODEL_FIELDS = {
    "chat": ("chat_model", "model_base_url", "model_api_key"),
    "vision": ("vision_model", "model_base_url", "model_api_key"),
    "rerank": ("rerank_model", "rerank_base_url", "rerank_api_key"),
}
router = APIRouter(prefix="/api/v1/model-configs", tags=["operations"])


class ModelConfigInput(Input):
    model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    base_url: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    api_key: SecretStr | None = None
    expected_version: int = Field(ge=0)

    @field_validator("base_url")
    @classmethod
    def valid_endpoint(cls, value):
        try:
            url = urlsplit(value)
            if (url.scheme in {"http", "https"} and url.hostname and not url.username
                    and url.password is None and not url.query and not url.fragment
                    and not any(char.isspace() or ord(char) < 32 for char in value)
                    and "\\" not in value):
                _ = url.port
                return value.rstrip("/")
        except ValueError:
            pass
        raise ValueError("模型地址应为不含凭据、参数或片段的 HTTP(S) 基础地址")

    @field_validator("api_key")
    @classmethod
    def valid_credential(cls, value):
        if value is None:
            return value
        raw = value.get_secret_value()
        if not 1 <= len(raw) <= 4096 or any(char.isspace() or ord(char) < 32 for char in raw):
            raise ValueError("密钥格式不正确")
        return value


def cipher(settings, usage):
    master = settings.model_config_secret or settings.jwt_secret
    key = hmac.digest(master.get_secret_value().encode(), f"knowledge-hub/model-config/{usage}/v1".encode(), "sha256")
    return Fernet(base64.urlsafe_b64encode(key))


def environment_values(settings, usage):
    model_field, url_field, key_field = MODEL_FIELDS[usage]
    return getattr(settings, model_field), getattr(settings, url_field), getattr(settings, key_field)


def resolve_model_settings(db, settings, *usages: ModelUsage):
    """一次读取所需的覆盖配置。chat 与 vision 分属不同任务，共用原有 Settings 接口。"""
    if "chat" in usages and "vision" in usages:
        raise ValueError("Chat and vision settings must be resolved separately")
    if not usages:
        return settings
    overrides = {}
    for row in db.scalars(select(ModelConfig).where(ModelConfig.usage.in_(usages))):
        try:
            credential = cipher(settings, row.usage).decrypt(row.credential.encode()).decode()
        except InvalidToken:
            raise ExternalServiceError("模型配置凭据无法读取", code="MODEL_CONFIG_CREDENTIAL") from None
        model_field, url_field, key_field = MODEL_FIELDS[row.usage]
        overrides.update({model_field: row.model, url_field: row.base_url, key_field: SecretStr(credential)})
    return settings.model_copy(update=overrides) if overrides else settings


def config_data(settings, usage, row):
    if row is not None:
        return {"usage": usage, "model": row.model, "base_url": row.base_url,
                "has_api_key": bool(row.credential), "version": row.version, "updated_at": row.updated_at}
    model, base_url, api_key = environment_values(settings, usage)
    # 兼容手动部署环境，但不回显其中可能存在的凭据或参数。
    try:
        endpoint = ModelConfigInput.valid_endpoint(base_url)
    except ValueError:
        endpoint = ""
    return {"usage": usage, "model": model, "base_url": endpoint,
            "has_api_key": bool(api_key.get_secret_value()), "version": 0, "updated_at": None}


@router.get("/{usage}")
def read_model_config(usage: ModelUsage, request: Request, user: Identity, db: DB):
    if not is_system_admin(user):
        raise HTTPException(403, "仅系统管理员可读取模型配置")
    return config_data(request.app.state.settings, usage, db.get(ModelConfig, usage))


@router.put("/{usage}")
def update_model_config(usage: ModelUsage, body: ModelConfigInput, request: Request, user: Identity, db: DB):
    if not is_system_admin(user):
        raise HTTPException(403, "仅系统管理员可更新模型配置")
    settings = request.app.state.settings
    db.scalar(select(PlatformState.id).where(PlatformState.id == 1).with_for_update())
    row = db.get(ModelConfig, usage)
    previous = config_data(settings, usage, row)
    if body.expected_version != previous["version"]:
        raise HTTPException(409, "模型配置已更新，请刷新后重试")
    if body.api_key is None and body.base_url != previous["base_url"]:
        raise HTTPException(422, "更换模型服务地址时请同时填写新密钥")
    if body.api_key is not None:
        credential = cipher(settings, usage).encrypt(body.api_key.get_secret_value().encode()).decode()
    elif row is not None:
        credential = row.credential
    else:
        key = environment_values(settings, usage)[2].get_secret_value()
        if not key:
            raise HTTPException(422, "请填写模型服务密钥")
        credential = cipher(settings, usage).encrypt(key.encode()).decode()
    if row is None:
        row = ModelConfig(usage=usage)
        db.add(row)
    row.model, row.base_url, row.credential = body.model, body.base_url, credential
    row.version, row.updated_at = previous["version"] + 1, datetime.now(timezone.utc)
    changed = [field for field in ("model", "base_url") if getattr(row, field) != previous[field]]
    if body.api_key is not None:
        changed.append("api_key")
    db.add(AuditEvent(id=str(uuid4()), actor_id=user.id, event_type="model_config_updated",
                      object_id=usage, details={"version": row.version, "changed_fields": changed}))
    db.commit()
    return config_data(settings, usage, row)
