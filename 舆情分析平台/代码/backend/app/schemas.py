"""输入、模型输出均严格校验；模拟转录不会冒充识别结果。"""
from datetime import datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")
class InputItem(Strict):
    id: str = Field(min_length=1, max_length=100)
    external_id: str = Field(min_length=1, max_length=100)
    source_id: str
    source_type: Literal["social","news","forum","short_video"]
    content_type: Literal["text","ocr_mock","asr_mock"] = "text"
    raw_text: str = Field(min_length=1,max_length=4000)
    author_alias: str
    influence_weight: float = Field(ge=0,le=1)
    published_at: datetime
    received_at: datetime
    observed_at: datetime
    likes: int | None = Field(default=0, ge=0)
    comments: int | None = Field(default=0, ge=0)
    shares: int | None = Field(default=0, ge=0)
    repost_of_external_id: str | None = None
    media_note: str = ""
    extraction_origin: Literal["synthetic"] = "synthetic"
    @field_validator("published_at","received_at","observed_at")
    @classmethod
    def timezone_required(cls, v):
        if v.tzinfo is None: raise ValueError("时间必须带时区")
        return v
    @model_validator(mode="after")
    def validate_times(self):
        if not self.raw_text.strip(): raise ValueError("空正文")
        if self.published_at > self.received_at or self.observed_at > self.received_at: raise ValueError("发布/观测时间不能晚于接收时间")
        return self
class Entity(Strict):
    name: str
    type: Literal["organization","person","product","event"]
    span: str
class Claim(Strict):
    text: str
    evidence_ids: list[str]
    span: str
class Semantic(Strict):
    content_id: str
    sentiment: Literal["positive","neutral","negative","unknown"]
    negative_emotions: list[Literal["anger","disappointment","fear","doubt"]] = []
    event_summary: str = Field(max_length=300)
    opinion_summary: str = Field(max_length=300)
    intent: str = Field(max_length=100)
    entities: list[Entity] = []
    claims: list[Claim] = []
    @model_validator(mode="after")
    def emotion_consistency(self):
        if self.sentiment != "negative" and self.negative_emotions: raise ValueError("非负向内容不能有负向细情绪")
        return self
class TopicInput(Strict):
    name: str = Field(min_length=1,max_length=100)
    include_any: list[str] = Field(min_length=1)
    exclude_any: list[str] = []
    aliases: dict[str,str] = {}
    active: bool = True
class RunInput(Strict):
    start: datetime
    end: datetime
    llm_mode: Literal["mock","live"] = "mock"
    embedding_mode: Literal["fixture","local"] = "fixture"
    event_threshold: float = Field(default=.40, gt=0,le=1)
    opinion_threshold: float = Field(default=.25,gt=0,le=1)
    request_key: str = Field(min_length=1,max_length=200)
    @model_validator(mode="after")
    def window(self):
        if self.start.tzinfo is None or self.end.tzinfo is None or self.end <= self.start: raise ValueError("时间窗口无效")
        if (self.end-self.start).total_seconds()>48*3600: raise ValueError("首版每次分析最多48小时")
        return self
class Paragraph(Strict):
    text: str = Field(min_length=1,max_length=2000)
    evidence_ids: list[str] = Field(min_length=1)
class Narrative(Strict):
    paragraphs: list[Paragraph] = Field(min_length=1,max_length=8)
