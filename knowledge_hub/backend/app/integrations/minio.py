"""MinIO 文档对象存储客户端。"""

import logging
from io import BytesIO
from pathlib import Path
from typing import NoReturn
from datetime import timedelta

from minio import Minio
from minio.deleteobjects import DeleteObject

from app.config import Settings
from app.errors import ExternalServiceError

logger = logging.getLogger(__name__)


class MinioStorage:
    """提供 bucket 初始化和最小对象读写能力。"""

    def __init__(self, client: Minio, *, bucket_name: str) -> None:
        self._client = client
        self.bucket_name = bucket_name

    @classmethod
    def from_settings(cls, settings: Settings) -> "MinioStorage":
        """根据统一配置创建 MinIO 客户端。"""

        client = Minio(
            settings.minio_endpoint,
            access_key=settings.minio_access_key.get_secret_value(),
            secret_key=settings.minio_secret_key.get_secret_value(),
            secure=settings.minio_secure,
        )
        return cls(client, bucket_name=settings.minio_bucket)

    def ensure_bucket(self) -> None:
        """确认目标 bucket 存在，不存在时创建。"""

        try:
            if not self._client.bucket_exists(self.bucket_name):
                self._client.make_bucket(self.bucket_name)
        # 集成边界统一接住 SDK、HTTP 和连接层异常。
        except Exception as error:  # noqa: BLE001
            self._raise_service_error("检查 bucket 失败", error)

    def upload_bytes(
        self,
        *,
        object_name: str,
        content: bytes,
        content_type: str = "application/octet-stream",
    ) -> None:
        """把内存中的字节数据上传到目标 bucket。"""

        try:
            self._client.put_object(
                self.bucket_name,
                object_name,
                BytesIO(content),
                length=len(content),
                content_type=content_type,
            )
        # 集成边界统一接住 SDK、HTTP 和连接层异常。
        except Exception as error:  # noqa: BLE001
            self._raise_service_error("上传对象失败", error)

    def upload_file(
        self,
        *,
        object_name: str,
        file_path: str | Path,
        content_type: str = "application/octet-stream",
    ) -> None:
        """把本地文件直接上传到目标 bucket。"""

        try:
            self._client.fput_object(
                self.bucket_name,
                object_name,
                str(file_path),
                content_type=content_type,
            )
        # 集成边界统一接住 SDK、HTTP 和连接层异常。
        except Exception as error:  # noqa: BLE001
            self._raise_service_error("上传文件失败", error)

    def download_bytes(self, *, object_name: str) -> bytes:
        """下载对象并返回完整字节内容。"""

        response = None
        try:
            response = self._client.get_object(
                self.bucket_name,
                object_name,
            )
            return response.read()
        # 集成边界统一接住 SDK、HTTP 和连接层异常。
        except Exception as error:  # noqa: BLE001
            self._raise_service_error("下载对象失败", error)
        finally:
            if response is not None:
                response.close()
                response.release_conn()

    def download_file(self, *, object_name: str, file_path: str | Path) -> None:
        """把原文件下载到 Worker 本地路径，供后续 Graph 节点读取。"""

        try:
            # fget_object 自行管理下载连接；这里不需要手动 close 响应对象。
            self._client.fget_object(
                bucket_name=self.bucket_name,
                object_name=object_name,
                file_path=str(file_path),
            )
        except Exception as error:  # noqa: BLE001
            self._raise_service_error("下载文件失败", error)

    def remove_object(self, *, object_name: str) -> None:
        """删除指定对象，主要供清理和后续文档删除流程使用。"""

        try:
            self._client.remove_object(
                self.bucket_name,
                object_name,
            )
        # 集成边界统一接住 SDK、HTTP 和连接层异常。
        except Exception as error:  # noqa: BLE001
            self._raise_service_error("删除对象失败", error)

    def remove_prefix(self, *, prefix: str) -> None:
        """递归删除目录式前缀下的全部对象。"""

        if not prefix.strip() or not prefix.endswith("/"):
            raise ValueError("删除前缀不能为空，并且必须以 '/' 结尾")

        try:
            objects = self._client.list_objects(
                self.bucket_name,
                prefix=prefix,
                recursive=True,
            )
            delete_objects = (
                DeleteObject(item.object_name)
                for item in objects
                if item.object_name is not None
            )
            delete_errors = list(
                self._client.remove_objects(
                    self.bucket_name,
                    delete_objects,
                )
            )

            if delete_errors:
                raise RuntimeError(f"MinIO 批量删除返回错误：{delete_errors!r}")
        # 集成边界统一接住 SDK、HTTP 和连接层异常。
        except Exception as error:  # noqa: BLE001
            self._raise_service_error("批量删除对象失败", error)

    def presigned_get_url(
        self,
        *,
        object_name: str,
        expires: timedelta = timedelta(hours=1),
    ) -> str:
        """为指定对象生成限时 GET 地址，不修改对象或 bucket 权限。"""
        try:
            return self._client.presigned_get_object(
                bucket_name=self.bucket_name,
                object_name=object_name,
                expires=expires,
            )
        except Exception as error:
            self._raise_service_error("生成对象读取地址失败", error)

    @staticmethod
    def _raise_service_error(
        action: str,
        error: Exception,
    ) -> NoReturn:
        """记录 SDK 异常并转换为项目统一异常。"""

        logger.exception("MinIO 操作失败：%s", action)
        raise ExternalServiceError(
            "MinIO 暂时不可用",
            code="MINIO_ERROR",
        ) from error
