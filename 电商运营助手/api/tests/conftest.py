"""课程测试使用内存 SQLite 和模型替身，隔离本机数据库与真实密钥。"""

import os

import pytest

os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["APP_ENV"] = "development"
os.environ["AUTH_SECRET_KEY"] = "course-test-secret-not-for-deployment"
for prefix in ("LLM", "IMAGE", "VIDEO"):
    os.environ[f"{prefix}_BASE_URL"] = ""
    os.environ[f"{prefix}_API_KEY"] = ""
    os.environ[f"{prefix}_MODEL"] = ""
for prefix in ("QWEN_IMAGE", "WAN_VIDEO"):
    os.environ[f"{prefix}_BASE_URL"] = ""
    os.environ[f"{prefix}_API_KEY"] = ""
os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = ""


@pytest.fixture(autouse=True)
def forbid_external_connections(monkeypatch):
    """所有课程测试必须使用替身，防止意外访问本机服务或收费供应商。"""
    import socket
    import sys

    original_connect = socket.socket.connect

    def forbidden(*args, **kwargs):
        raise AssertionError("External connections are forbidden in course tests; use a mock.")

    def guarded_connect(sock, address):
        # Windows 的 asyncio 用标准库 socketpair 建立内部唤醒管道。
        # 仅放行该内部调用，不放行 Redis、数据库或供应商连接。
        if sys._getframe(1).f_code.co_name == "_fallback_socketpair":
            return original_connect(sock, address)
        return forbidden()

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
