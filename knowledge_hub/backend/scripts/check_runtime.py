"""启动前只读检查，仅打印服务状态，不输出连接串。"""
from redis import Redis
from sqlalchemy import select

from app.config import Settings
from app.database import make_engine
from app.models import PlatformState


def main():
    try:
        settings = Settings()
        url = settings.broker_url()
    except Exception:
        raise SystemExit("Runtime configuration incomplete; check HUB_DATABASE_URL, HUB_JWT_SECRET and HUB_REDIS_URL.") from None
    engine = make_engine(settings)
    try:
        with engine.connect() as connection:
            if connection.scalar(select(PlatformState.id).where(PlatformState.id == 1)) != 1:
                raise ValueError("schema not initialized")
    except Exception:
        raise SystemExit("PostgreSQL hub_v1 is not ready; run migrations and initialize accounts.") from None
    finally:
        engine.dispose()
    try:
        with Redis.from_url(url, socket_connect_timeout=5, socket_timeout=5) as client:
            client.ping()
    except Exception:
        raise SystemExit("Redis connection failed; check this project's dedicated configuration.") from None
    print("PostgreSQL hub_v1 and Redis ready.")


if __name__ == "__main__":
    main()
