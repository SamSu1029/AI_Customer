"""每次问答尝试的服务端预算，实际用量与保守估算分开。"""
import json
from time import monotonic


class AgentBudgetExceeded(Exception):
    pass


def input_size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


class AgentBudget:
    max_tools = 4
    max_decisions = 6
    max_model_calls = 16  # 路由、决策、四次各含两次模型调用的搜索及最终回答。
    input_limit = 12000
    output_limit = 2000

    def __init__(self):
        self.deadline = monotonic() + 120
        self.tools = 0
        self.decisions = 0
        self.calls = []

    def remaining(self):
        seconds = self.deadline - monotonic()
        if seconds <= 0:
            raise AgentBudgetExceeded("问答时间预算已用完")
        return seconds

    def use_tool(self):
        self.remaining()
        if self.tools >= self.max_tools:
            raise AgentBudgetExceeded("知识工具调用预算已用完")
        self.tools += 1

    def start_model(self, stage, payload, max_output):
        timeout = min(60, self.remaining())
        if (len(self.calls) >= self.max_model_calls or input_size(payload) > self.input_limit
                or not 0 <= max_output <= self.output_limit):
            raise AgentBudgetExceeded("模型调用或输入输出预算已用完")
        if stage == "decision":
            if self.decisions >= self.max_decisions:
                raise AgentBudgetExceeded("问答决策预算已用完")
            self.decisions += 1
        self.calls.append({"stage": stage, "usage": None})
        return timeout, self.calls[-1]
