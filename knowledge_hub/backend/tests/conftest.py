import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, Session
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.main import create_app
from app.models import Base
from app.seed import seed


@pytest.fixture
def setup():
    real_pg = os.environ.get("HUB_TEST_REAL_PG") == "1"
    settings = Settings() if real_pg else Settings(
        _env_file=None, database_url="sqlite+pysqlite:///:memory:",
        jwt_secret="test-only-not-a-live-secret-0123456789", demo_password="Test-only-password-123")
    if real_pg:
        engine = create_engine(settings.database_url.get_secret_value(), hide_parameters=True)
    else:
        engine = create_engine(settings.database_url.get_secret_value(), poolclass=StaticPool,
                               connect_args={"check_same_thread": False},
                               execution_options={"schema_translate_map": {"hub_v1": None}})
        @event.listens_for(engine, "connect")
        def foreign_keys(connection, record):
            connection.execute("PRAGMA foreign_keys=ON")
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            seed(session, settings.demo_password.get_secret_value())
    connection = engine.connect()
    transaction = connection.begin()
    sessions = sessionmaker(bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint")
    with TestClient(create_app(settings, sessions)) as client:
        yield client, settings, sessions
    # 真 PG 测试在外层事务中执行，回滚本次测试记录，不清空或重建业务库。
    transaction.rollback(); connection.close(); engine.dispose()


@pytest.fixture
def client(setup):
    return setup[0]


@pytest.fixture
def login(setup):
    client, settings, _ = setup
    def sign_in(username):
        response = client.post("/api/v1/auth/login", json={"username": username, "password": settings.demo_password.get_secret_value()})
        assert response.status_code == 200
        return {"Authorization": "Bearer " + response.json()["access_token"]}
    return sign_in
