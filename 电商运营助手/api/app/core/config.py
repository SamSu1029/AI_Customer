from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

API_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    app_name: str = "Ecommerce Operation Assistant API"
    app_env: str = Field(default="development", alias="APP_ENV")
    database_url: str = Field(..., alias="DATABASE_URL")
    api_cors_origins: str = Field(default="http://localhost:3000,http://127.0.0.1:3000", alias="API_CORS_ORIGINS")
    redis_url: str = Field(default="redis://127.0.0.1:6379/0", alias="REDIS_URL")
    task_queue_backend: str = Field(default="inline", alias="TASK_QUEUE_BACKEND")
    celery_task_default_queue: str = Field(default="generation", alias="CELERY_TASK_DEFAULT_QUEUE")
    celery_agent_queue: str = Field(default="agent", alias="CELERY_AGENT_QUEUE")
    celery_agent_workflow_queue: str = Field(default="agent.workflow", alias="CELERY_AGENT_WORKFLOW_QUEUE")
    celery_maintenance_queue: str = Field(default="maintenance", alias="CELERY_MAINTENANCE_QUEUE")
    agent_checkpoint_database_url: str | None = Field(default=None, alias="AGENT_CHECKPOINT_DATABASE_URL")
    agent_checkpoint_host: str = Field(default="127.0.0.1", alias="AGENT_CHECKPOINT_HOST")
    agent_checkpoint_port: int = Field(default=5433, alias="AGENT_CHECKPOINT_PORT")
    agent_checkpoint_user: str = Field(default="agent", alias="AGENT_CHECKPOINT_USER")
    agent_checkpoint_password: str = Field(default="agent", alias="AGENT_CHECKPOINT_PASSWORD")
    agent_checkpoint_database: str = Field(default="agent_checkpoints", alias="AGENT_CHECKPOINT_DATABASE")
    agent_max_total_tokens: int = Field(default=12000, alias="AGENT_MAX_TOTAL_TOKENS")
    agent_max_revisions: int = Field(default=1, alias="AGENT_MAX_REVISIONS")
    otel_service_name: str = Field(default="ecommerce-operation-agent", alias="OTEL_SERVICE_NAME")
    otel_exporter_otlp_endpoint: str | None = Field(default=None, alias="OTEL_EXPORTER_OTLP_ENDPOINT")
    auth_secret_key: str = Field(default="dev-auth-secret-change-me", alias="AUTH_SECRET_KEY")
    auth_token_expire_minutes: int = Field(default=60 * 24 * 7, alias="AUTH_TOKEN_EXPIRE_MINUTES")
    llm_base_url: str | None = Field(default=None, alias="LLM_BASE_URL")
    llm_api_key: str | None = Field(default=None, alias="LLM_API_KEY")
    llm_model: str | None = Field(default=None, alias="LLM_MODEL")
    image_provider: str | None = Field(default=None, alias="IMAGE_PROVIDER")
    image_base_url: str | None = Field(default=None, alias="IMAGE_BASE_URL")
    image_api_key: str | None = Field(default=None, alias="IMAGE_API_KEY")
    image_model: str | None = Field(default=None, alias="IMAGE_MODEL")
    image_size: str = Field(default="1024*1024", alias="IMAGE_SIZE")
    image_workspace_id: str | None = Field(default=None, alias="IMAGE_WORKSPACE_ID")
    image_poll_interval_seconds: int = Field(default=5, alias="IMAGE_POLL_INTERVAL_SECONDS")
    image_poll_max_attempts: int = Field(default=24, alias="IMAGE_POLL_MAX_ATTEMPTS")
    video_provider: str | None = Field(default=None, alias="VIDEO_PROVIDER")
    video_base_url: str | None = Field(default=None, alias="VIDEO_BASE_URL")
    video_api_key: str | None = Field(default=None, alias="VIDEO_API_KEY")
    video_model: str | None = Field(default=None, alias="VIDEO_MODEL")
    video_size: str = Field(default="1280*720", alias="VIDEO_SIZE")
    video_duration: int = Field(default=2, alias="VIDEO_DURATION")
    video_workspace_id: str | None = Field(default=None, alias="VIDEO_WORKSPACE_ID")
    video_poll_interval_seconds: int = Field(default=10, alias="VIDEO_POLL_INTERVAL_SECONDS")
    video_poll_max_attempts: int = Field(default=36, alias="VIDEO_POLL_MAX_ATTEMPTS")

    # 千问文生图（DashScope 异步调用）独立配置，避免与即梦图片配置互相覆盖。
    qwen_image_base_url: str | None = Field(
        default=None,
        alias="QWEN_IMAGE_BASE_URL",
    )
    qwen_image_api_key: str | None = Field(default=None, alias="QWEN_IMAGE_API_KEY")
    qwen_image_model: str = Field(default="qwen-image-3.0", alias="QWEN_IMAGE_MODEL")
    qwen_image_size: str = Field(default="1024*1024", alias="QWEN_IMAGE_SIZE")
    qwen_image_workspace_id: str | None = Field(default=None, alias="QWEN_IMAGE_WORKSPACE_ID")
    qwen_image_n: int = Field(default=1, alias="QWEN_IMAGE_N")
    qwen_image_prompt_extend: bool = Field(default=True, alias="QWEN_IMAGE_PROMPT_EXTEND")
    qwen_image_watermark: bool = Field(default=False, alias="QWEN_IMAGE_WATERMARK")
    qwen_image_negative_prompt: str | None = Field(
        default=None,
        alias="QWEN_IMAGE_NEGATIVE_PROMPT",
    )
    qwen_image_poll_interval_seconds: int = Field(
        default=10,
        alias="QWEN_IMAGE_POLL_INTERVAL_SECONDS",
    )
    qwen_image_poll_max_attempts: int = Field(
        default=60,
        alias="QWEN_IMAGE_POLL_MAX_ATTEMPTS",
    )

    # 万相3.0 文生视频（DashScope 异步调用）独立配置，避免与即梦视频配置互相覆盖。
    wan_video_base_url: str | None = Field(
        default=None,
        alias="WAN_VIDEO_BASE_URL",
    )
    wan_video_api_key: str | None = Field(default=None, alias="WAN_VIDEO_API_KEY")
    wan_video_model: str = Field(default="wan3.0-video-prime", alias="WAN_VIDEO_MODEL")
    wan_video_resolution: str = Field(default="720P", alias="WAN_VIDEO_RESOLUTION")
    wan_video_ratio: str = Field(default="16:9", alias="WAN_VIDEO_RATIO")
    wan_video_duration: int = Field(default=5, alias="WAN_VIDEO_DURATION")
    wan_video_audio: bool = Field(default=True, alias="WAN_VIDEO_AUDIO")
    wan_video_prompt_extend: bool = Field(default=True, alias="WAN_VIDEO_PROMPT_EXTEND")
    wan_video_watermark: bool = Field(default=False, alias="WAN_VIDEO_WATERMARK")
    wan_video_seed: int = Field(default=-1, alias="WAN_VIDEO_SEED")
    wan_video_workspace_id: str | None = Field(default=None, alias="WAN_VIDEO_WORKSPACE_ID")
    wan_video_poll_interval_seconds: int = Field(
        default=15,
        alias="WAN_VIDEO_POLL_INTERVAL_SECONDS",
    )
    wan_video_poll_max_attempts: int = Field(
        default=60,
        alias="WAN_VIDEO_POLL_MAX_ATTEMPTS",
    )

    model_config = SettingsConfigDict(env_file=API_DIR / ".env", env_file_encoding="utf-8", extra="ignore")

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip().rstrip("/") for origin in self.api_cors_origins.split(",") if origin]

    @property
    def agent_checkpoint_connection_url(self) -> str:
        if self.agent_checkpoint_database_url:
            return self.agent_checkpoint_database_url
        user = quote(self.agent_checkpoint_user, safe="")
        password = quote(self.agent_checkpoint_password, safe="")
        database = quote(self.agent_checkpoint_database, safe="")
        return f"postgresql://{user}:{password}@{self.agent_checkpoint_host}:{self.agent_checkpoint_port}/{database}"


    @model_validator(mode="after")
    def validate_production_secrets(self) -> "Settings":
        """校验productionsecrets，把配置或输入约束收敛为下游可直接使用的稳定数据。"""
        # 先处理输入与边界条件，再执行核心逻辑，最后返回稳定且可验证的结果。
        if self.agent_max_revisions < 0 or self.agent_max_revisions > 3:
            raise ValueError("AGENT_MAX_REVISIONS must be between 0 and 3")
        if self.agent_max_total_tokens < 1000:
            raise ValueError("AGENT_MAX_TOTAL_TOKENS must be at least 1000")
        if self.app_env.lower() in {"prod", "production"}:
            # 生产环境不能使用开发默认密钥，否则所有 token 都会暴露在可预测签名下。
            if _is_placeholder_or_weak(self.auth_secret_key, min_length=32):
                raise ValueError("Production requires AUTH_SECRET_KEY to be a random secret with at least 32 characters.")
            checkpoint_password = self.agent_checkpoint_password
            if self.agent_checkpoint_database_url:
                try:
                    checkpoint_password = make_url(self.agent_checkpoint_database_url).password or ""
                except Exception as exc:
                    raise ValueError("AGENT_CHECKPOINT_DATABASE_URL is invalid.") from exc
            if _is_placeholder_or_weak(checkpoint_password, min_length=16):
                raise ValueError("Production requires a strong Agent checkpoint database password.")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()


def _is_placeholder_or_weak(value: str, *, min_length: int) -> bool:
    normalized = value.strip().lower()
    return len(value) < min_length or normalized.startswith("replace_with_") or normalized in {"agent", "password"}
