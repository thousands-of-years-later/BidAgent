from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.domain.document_ir import DocumentBlockType
from app.domain.product_model_scope import normalized_model_key


class HeadingScopeDecision(StrEnum):
    """标题使用父级范围或声明新的具体型号范围。"""

    INHERIT = "INHERIT"
    EXPLICIT = "EXPLICIT"


class HeadingScopeOutput(BaseModel):
    """单个标题的严格 LLM JSON 输出。"""

    model_config = ConfigDict(extra="forbid")

    decision: HeadingScopeDecision
    models: tuple[str, ...]
    evidence_block_id: str = Field(min_length=1)
    reason: str

    @field_validator("models")
    @classmethod
    def normalize_models(cls, models: tuple[str, ...]) -> tuple[str, ...]:
        stripped = tuple(model.strip() for model in models)
        if any(not model for model in stripped):
            raise ValueError("heading models must be concrete")
        if len({normalized_model_key(model) for model in stripped}) != len(stripped):
            raise ValueError("heading models must be distinct")
        return stripped

    @model_validator(mode="after")
    def validate_decision(self) -> "HeadingScopeOutput":
        if self.decision is HeadingScopeDecision.INHERIT and self.models:
            raise ValueError("INHERIT heading must not return models")
        if self.decision is HeadingScopeDecision.EXPLICIT and not self.models:
            raise ValueError("EXPLICIT heading requires models")
        return self


class BodyScopeDecision(StrEnum):
    """正文证据是否足以完成型号事实拆分。"""

    NEED_MORE = "NEED_MORE"
    COMPLETE = "COMPLETE"


class BodyScopeFragmentCategory(StrEnum):
    """拆分内容属于标题继承范围或文中显式型号事实。"""

    INHERITED = "INHERITED"
    MODEL_FACT = "MODEL_FACT"


class BodyScopeInputBlock(BaseModel):
    """允许发送给正文 LLM 的最小文本块。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    block_id: str = Field(min_length=1)
    block_type: DocumentBlockType
    text: str = Field(min_length=1)

    @model_validator(mode="after")
    def require_body_type(self) -> "BodyScopeInputBlock":
        if self.block_type not in {DocumentBlockType.TEXT, DocumentBlockType.LIST}:
            raise ValueError("only TEXT and LIST blocks may be sent to body scope LLM")
        return self


class BodyScopeFragment(BaseModel):
    """LLM 从累计正文中提取的单个范围事实片段。"""

    model_config = ConfigDict(extra="forbid")

    category: BodyScopeFragmentCategory
    content: str = Field(min_length=1)
    models: tuple[str, ...]

    @field_validator("content")
    @classmethod
    def strip_content(cls, content: str) -> str:
        stripped = content.strip()
        if not stripped:
            raise ValueError("body fragment content must not be blank")
        return stripped

    @field_validator("models")
    @classmethod
    def validate_models(cls, models: tuple[str, ...]) -> tuple[str, ...]:
        stripped = tuple(model.strip() for model in models)
        if any(not model for model in stripped):
            raise ValueError("body fragment models must be concrete")
        if len({normalized_model_key(model) for model in stripped}) != len(stripped):
            raise ValueError("body fragment models must be distinct")
        return stripped

    @model_validator(mode="after")
    def validate_category(self) -> "BodyScopeFragment":
        if self.category is BodyScopeFragmentCategory.INHERITED and self.models:
            raise ValueError("INHERITED fragment must not return models")
        if self.category is BodyScopeFragmentCategory.MODEL_FACT and not self.models:
            raise ValueError("MODEL_FACT fragment requires models")
        return self


class BodyScopeOutput(BaseModel):
    """正文累计窗口的严格 LLM JSON 输出。"""

    model_config = ConfigDict(extra="forbid")

    decision: BodyScopeDecision
    fragments: tuple[BodyScopeFragment, ...]
    evidence_block_ids: tuple[str, ...]
    reason: str

    @model_validator(mode="after")
    def validate_decision(self) -> "BodyScopeOutput":
        if self.decision is BodyScopeDecision.NEED_MORE and self.fragments:
            raise ValueError("NEED_MORE must not return fragments")
        if self.decision is BodyScopeDecision.COMPLETE and not self.fragments:
            raise ValueError("COMPLETE requires at least one fragment")
        if len(set(self.evidence_block_ids)) != len(self.evidence_block_ids):
            raise ValueError("evidence block ids must be distinct")
        return self
