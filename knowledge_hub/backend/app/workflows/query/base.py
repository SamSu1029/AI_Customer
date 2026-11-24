"""节点执行边界。业务错误只记录阶段和错误码。"""
from abc import ABC, abstractmethod
import logging

from app.errors import AppError
from app.workflows.query.state import QueryState

logger = logging.getLogger(__name__)


class NodeBase(ABC):
    name: str

    def __call__(self, state: QueryState) -> dict:
        try:
            return self.process(state)
        except AppError as error:
            error.details.setdefault("node", self.name)
            logger.warning("query node failed task_id=%s node=%s code=%s", state["task_id"], self.name, error.code)
            raise

    @abstractmethod
    def process(self, state: QueryState) -> dict:
        """只返回本节点更新的状态字段。"""
