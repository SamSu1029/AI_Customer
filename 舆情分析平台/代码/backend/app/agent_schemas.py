"""S3-v0.2 的纯数据契约；导入不访问数据库、环境、文件或网络。

AgentDecision 提供与现有 JSON 模式一致的 model_json_schema /
model_validate_json / model_dump 接口，线上 JSON 没有 root 包装层。
HandoffPacket 的 Python 属性 from_role 在线上序列化为 from。

本模块只验证结构。B2/B3 必须检查登录权限、Agent 阶段/工具权限、
快照归属、原文/hash/指标真实性、实际交接使用情况和预算。
CandidateEnvelope 的 ID/hash 由执行器生成；模型 finish 只能提交正文。
review 的 pass 不代表可采纳或业务审核通过。
"""
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, RootModel, model_validator

from .schemas import Strict

Scenario = Literal["dispute", "check", "response"]
AgentRole = Literal["analyst", "verifier", "responder"]  # 不等同登录角色
AgentMode = Literal["mock", "live"]
ToolName = Literal[
    "read_metrics", "read_analysis", "find_evidence",
    "read_sources", "read_duplicates", "read_actions",
]
SectionKind = Literal["propagation", "focus", "assessment", "response", "action"]
StatementNature = Literal["source_statement", "assessment", "suggestion"]
ReviewVerdict = Literal["pass", "revise", "reject"]
Support = Literal["supported", "refuted", "insufficient"]

Identifier = Annotated[str, Field(min_length=1, max_length=100, pattern=r"\S")]
Hash256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Note = Annotated[str, Field(min_length=1, max_length=1000, pattern=r"\S")]
ReferenceIds = Annotated[list[Identifier], Field(max_length=40)]
Notes = Annotated[list[Note], Field(max_length=20)]


class InvestigationInput(Strict):
    event_id: Identifier
    run_id: Identifier
    scenario: Scenario
    question: Note
    agent_mode: AgentMode
    request_key: Annotated[str, Field(min_length=1, max_length=200, pattern=r"\S")]


class ReadMetricsArgs(Strict):
    scope: Literal["period", "hour", "risk"]


class ReadAnalysisArgs(Strict):
    kind: Literal["opinions", "entities", "timeline", "explicit_links"]


class FindEvidenceArgs(Strict):
    """关键词（OR 匹配）或观点ID二选一；页码从1开始，最多10项/页。"""
    keywords: list[Annotated[str, Field(min_length=1, max_length=100, pattern=r"\S")]] = Field(
        default_factory=list, max_length=5
    )
    opinion_id: Identifier | None = None
    page: int = Field(default=1, ge=1, le=200, strict=True)
    page_size: int = Field(default=10, ge=1, le=10, strict=True)

    @model_validator(mode="after")
    def one_selector(self):
        if bool(self.keywords) == (self.opinion_id is not None):
            raise ValueError("keywords 与 opinion_id 必须且只能提供一种")
        return self


class ReadSourcesArgs(Strict):
    source_ids: list[Identifier] = Field(min_length=1, max_length=5)


class ReadDuplicatesArgs(Strict):
    source_id: Identifier


class ReadActionsArgs(Strict):
    pass


class ReadMetricsAction(Strict):
    action: Literal["tool"]
    name: Literal["read_metrics"]
    args: ReadMetricsArgs


class ReadAnalysisAction(Strict):
    action: Literal["tool"]
    name: Literal["read_analysis"]
    args: ReadAnalysisArgs


class FindEvidenceAction(Strict):
    action: Literal["tool"]
    name: Literal["find_evidence"]
    args: FindEvidenceArgs


class ReadSourcesAction(Strict):
    action: Literal["tool"]
    name: Literal["read_sources"]
    args: ReadSourcesArgs


class ReadDuplicatesAction(Strict):
    action: Literal["tool"]
    name: Literal["read_duplicates"]
    args: ReadDuplicatesArgs


class ReadActionsAction(Strict):
    action: Literal["tool"]
    name: Literal["read_actions"]
    args: ReadActionsArgs


ToolAction = Annotated[
    ReadMetricsAction | ReadAnalysisAction | FindEvidenceAction
    | ReadSourcesAction | ReadDuplicatesAction | ReadActionsAction,
    Field(discriminator="name"),
]


class EvidenceRef(Strict):
    source_id: Identifier
    raw_hash: Hash256
    # 保留逐字原文，不strip或规范化空格/标点。
    quote: Annotated[str, Field(min_length=1, max_length=4000, pattern=r"\S")]


class MetricRef(Strict):
    """工具返回的稳定标识；不接受模型填入统计值或任意查询路径。"""
    metric_ref: Identifier


class CitedText(Strict):
    text: Annotated[str, Field(min_length=1, max_length=2000, pattern=r"\S")]
    nature: StatementNature
    evidence_refs: list[EvidenceRef] = Field(default_factory=list, max_length=20)
    metric_refs: list[MetricRef] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def source_statement_has_reference(self):
        if self.nature == "source_statement" and not self.evidence_refs:
            raise ValueError("来源陈述必须带原文引用")
        return self


class Finding(CitedText):
    finding_id: Identifier
    support: Support | None = None


class HandoffPacket(Strict):
    model_config = ConfigDict(extra="forbid", serialize_by_alias=True)

    handoff_id: Identifier
    from_role: AgentRole = Field(alias="from")
    to: AgentRole
    snapshot_hash: Hash256
    task: Note
    findings: list[Finding] = Field(default_factory=list, max_length=20)
    evidence_refs: list[EvidenceRef] = Field(default_factory=list, max_length=40)
    metric_refs: list[MetricRef] = Field(default_factory=list, max_length=40)
    unknowns: Notes = Field(default_factory=list)
    limitations: Notes = Field(default_factory=list)
    pending_tasks: Notes = Field(default_factory=list)


class AnswerSection(CitedText):
    kind: SectionKind


class CandidateResult(Strict):
    scenario: Scenario
    answer_sections: list[AnswerSection] = Field(min_length=1, max_length=16)
    evidence_refs: list[EvidenceRef] = Field(default_factory=list, max_length=40)
    metric_refs: list[MetricRef] = Field(default_factory=list, max_length=40)
    unknowns: Notes = Field(default_factory=list)
    limitations: Notes = Field(default_factory=list)
    used_handoff_ids: ReferenceIds
    used_finding_ids: ReferenceIds
    stop_reason: Note | None = None

    @model_validator(mode="after")
    def required_sections(self):
        required = {
            "dispute": {"focus"}, "check": {"assessment"},
            "response": {"response", "action"},
        }[self.scenario]
        if not required <= {section.kind for section in self.answer_sections}:
            raise ValueError("缺少当前场景必需的结果段落")
        return self


class CandidateEnvelope(Strict):
    """执行器持有/交给复核方的不可变候选封装，不是模型finish的入参。"""
    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_id: Identifier
    candidate_hash: Hash256
    candidate: CandidateResult


class HandoffAction(Strict):
    action: Literal["handoff"]
    to: AgentRole
    packet: HandoffPacket

    @model_validator(mode="after")
    def matching_recipient(self):
        if self.to != self.packet.to:
            raise ValueError("handoff.to 必须与 packet.to 一致")
        return self


class FinishAction(Strict):
    action: Literal["finish"]
    candidate: CandidateResult


class ReviewAction(Strict):
    action: Literal["review"]
    candidate_id: Identifier
    candidate_hash: Hash256
    verdict: ReviewVerdict
    issues: Notes
    used_handoff_ids: ReferenceIds
    used_finding_ids: ReferenceIds

    @model_validator(mode="after")
    def revision_has_issues(self):
        if self.verdict != "pass" and not self.issues:
            raise ValueError("revise/reject 必须说明问题")
        return self


class StopAction(Strict):
    action: Literal["stop"]
    code: Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[A-Z][A-Z0-9_]*$")]
    summary: Note


AgentAction = Annotated[
    ToolAction | HandoffAction | FinishAction | ReviewAction | StopAction,
    Field(discriminator="action"),
]


class AgentDecision(RootModel[AgentAction]):
    """先按action、工具动作再按name判别；叶子对象均extra=forbid。"""
    model_config = ConfigDict(serialize_by_alias=True)


__all__ = [
    "Scenario", "AgentRole", "AgentMode", "ToolName", "SectionKind",
    "StatementNature", "ReviewVerdict", "Support", "InvestigationInput",
    "ReadMetricsArgs", "ReadAnalysisArgs", "FindEvidenceArgs", "ReadSourcesArgs",
    "ReadDuplicatesArgs", "ReadActionsArgs", "ReadMetricsAction", "ReadAnalysisAction",
    "FindEvidenceAction", "ReadSourcesAction", "ReadDuplicatesAction", "ReadActionsAction",
    "ToolAction", "EvidenceRef", "MetricRef", "Finding", "HandoffPacket",
    "AnswerSection", "CandidateResult", "CandidateEnvelope", "HandoffAction",
    "FinishAction", "ReviewAction", "StopAction", "AgentAction", "AgentDecision",
]
