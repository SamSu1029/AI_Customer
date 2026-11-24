from pathlib import Path
from functools import lru_cache
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="HUB_", env_file=Path(__file__).resolve().parents[1] / ".env",
        extra="ignore", hide_input_in_errors=True
    )
    database_url: SecretStr
    jwt_secret: SecretStr
    model_config_secret: SecretStr | None = None
    demo_password: SecretStr = SecretStr("")
    token_minutes: int = Field(default=60, ge=1, le=1440)
    # 实际逻辑DB经核对后配置，不默认占用共享实例中的某个DB。
    redis_url: SecretStr | None = None
    broker_visibility_seconds: int = Field(default=7200, ge=600)
    event_ttl_seconds: int = Field(default=86400, ge=60)
    event_max_length: int = Field(default=10000, ge=100)
    event_block_ms: int = Field(default=1000, ge=10, le=15000)
    workspace_dir: Path = Path(__file__).resolve().parents[2] / "data" / "workspace"
    minio_endpoint: str = "192.168.10.88:9000"
    minio_access_key: SecretStr = SecretStr("")
    minio_secret_key: SecretStr = SecretStr("")
    minio_secure: bool = False
    minio_bucket: str = "knowledge-hub"
    milvus_uri: str = "http://192.168.10.88:19530"
    milvus_collection: str = "knowledge_hub_chunks_v1"
    embedding_model: str = "D:/data/ai_models/modelscope_cache/models/models/BAAI--bge-m3/snapshots/master"
    embedding_device: str = "cuda:0"
    mineru_base_url: str = "https://mineru.net/api/v4"
    mineru_token: SecretStr = SecretStr("")
    chat_model: str = ""
    agent_structure_max_retries: int = Field(default=3, ge=0, le=3)
    vision_model: str = ""
    vision_concurrency: int = Field(default=16, ge=1, le=16)
    model_base_url: str = ""
    model_api_key: SecretStr = SecretStr("")
    rerank_model: str = ""
    rerank_base_url: str = ""
    rerank_api_key: SecretStr = SecretStr("")
    rerank_min_score: float = Field(default=0.5, ge=0, le=1)
    rerank_top_k: int = Field(default=5, ge=1, le=10)
    # 真实合成样例验证后配置；空值表示受限相关性尚未校准。
    restricted_cosine_threshold: float | None = Field(default=None, ge=-1, le=1)

    @field_validator("jwt_secret", "model_config_secret")
    @classmethod
    def validate_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < 32:
            raise ValueError("Secret must contain at least 32 characters")
        return value

    @field_validator("redis_url")
    @classmethod
    def validate_redis(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return value
        try:
            parsed = urlsplit(value.get_secret_value())
            valid = (parsed.scheme in {"redis", "rediss"} and parsed.hostname
                     and parsed.path[1:].isdigit() and not parsed.query and not parsed.fragment)
            if not valid or int(parsed.path[1:]) in {0, 1}:
                raise ValueError
            _ = parsed.port
        except ValueError:
            raise ValueError("Configure a dedicated Redis DB; DB 0 and 1 are reserved") from None
        return value

    def broker_url(self) -> str:
        if self.redis_url is None:
            raise ValueError("HUB_REDIS_URL is required for task workers")
        return self.redis_url.get_secret_value()


@lru_cache
def get_settings() -> Settings:
    return Settings()
