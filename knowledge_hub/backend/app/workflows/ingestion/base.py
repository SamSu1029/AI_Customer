from abc import ABC, abstractmethod
import logging
import time
from typing import Any

from app.errors import AppError
from app.workflows.ingestion.state import IngestionState


logger = logging.getLogger(__name__)


class NodeBase(ABC):
    name: str = "node_base"

    def __init__(self) -> None:
        if self.name == "node_base":
            raise ValueError(f"子类 {self.__class__.__name__} 必须覆盖 name 类属性")

    def __call__(self, state: IngestionState) -> dict[str, Any]:
        task_id = state["task_id"]
        start_time = time.monotonic()

        logger.info("node_started task_id=%s node=%s", task_id, self.name)

        try:
            result = self.process(state)
        except AppError as error:
            error.details.setdefault("node", self.name)
            logger.warning(
                "节点业务异常 task_id=%s 节点=%s 错误码=%s 原因=%s",
                task_id,
                self.name,
                error.code,
                error.message,
            )
            raise
        except Exception:
            logger.exception(
                "节点执行失败 task_id=%s 节点=%s",
                task_id,
                self.name,
            )
            raise

        duration_ms = round((time.monotonic() - start_time) * 1000, 1)
        logger.info(
            "节点执行完成 task_id=%s 节点=%s 耗时_ms=%s",
            task_id,
            self.name,
            duration_ms,
        )
        return result

    @abstractmethod
    def process(self, state: IngestionState) -> dict[str, Any]:
        """处理当前节点，只返回需要更新的 State 字段。"""
        raise NotImplementedError
