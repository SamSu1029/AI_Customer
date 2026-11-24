"""应用统一异常定义。

业务代码只抛出这里定义的异常，不直接向 API 层泄露
数据库、模型 SDK 或其他外部服务的原始异常。
"""

from http import HTTPStatus
from typing import Any


class AppError(Exception):
    """所有可预期业务异常的基类。"""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        http_status: int = HTTPStatus.INTERNAL_SERVER_ERROR,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)

        self.code = code
        self.message = message
        self.http_status = int(http_status)
        self.details = details or {}


class NotFoundError(AppError):
    """请求的业务资源不存在。"""

    def __init__(
        self,
        message: str = "请求的资源不存在",
        *,
        code: str = "RESOURCE_NOT_FOUND",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code=code,
            message=message,
            http_status=HTTPStatus.NOT_FOUND,
            details=details,
        )


class ExternalServiceError(AppError):
    """调用模型、存储或其他外部服务失败。"""

    def __init__(
        self,
        message: str = "外部服务调用失败",
        *,
        code: str = "EXTERNAL_SERVICE_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code=code,
            message=message,
            http_status=HTTPStatus.BAD_GATEWAY,
            details=details,
        )


class ValidationBusinessError(AppError):
    """参数格式正确，但不满足当前业务规则。"""

    def __init__(
        self,
        message: str = "请求不满足业务规则",
        *,
        code: str = "BUSINESS_VALIDATION_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code=code,
            message=message,
            http_status=HTTPStatus.UNPROCESSABLE_ENTITY,
            details=details,
        )
